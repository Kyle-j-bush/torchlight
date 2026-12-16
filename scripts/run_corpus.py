# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""Scan the fetched real-world corpus and build the labeling sheet.

    python -m scripts.run_corpus
    python -m scripts.run_corpus --manifest corpus/heldout.yaml

For every repo in the manifest (default corpus/manifest.yaml) this runs Torchlight (all rules, no
project config) in a subprocess and records exit status, wall time, scan errors
and crashes. Raw JSON/SARIF go to corpus/out/ (gitignored, they contain
third-party snippets). It then rewrites:

- corpus/findings.csv  committed labeling sheet: no source text, permalinks only.
  Existing triage/label/note columns are preserved by finding id; findings that
  disappear are kept with status=removed so rule changes can be reviewed.
- corpus/results.json  committed per-repo, per-rule counts and scan errors.
- corpus/out/findings-with-context.csv  the same rows plus a 5-line snippet.

Any other manifest writes corpus/<stem>-findings.csv, corpus/<stem>-results.json
and corpus/out/<stem>/ instead, so the held-out set never mixes with the dev set.
"""

import argparse
import csv
import hashlib
import json
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from scripts.corpus_triage import LEAST_SURE, TRIAGE
from scripts.fetch_corpus import CHECKOUTS, MANIFEST, REPO, code_lines, load_manifest
from torchlight.diagnostics import RULES

OUT = REPO / "corpus" / "out"
SHEET = REPO / "corpus" / "findings.csv"
RESULTS = REPO / "corpus" / "results.json"
TIMEOUT = 600
RULE_IDS = sorted(RULES)
COLUMNS = [
    "id", "status", "repo", "rule", "file", "cell", "line", "permalink",
    "message", "evidence", "pattern", "suggested_label", "confidence",
    "suggested_reason", "label", "note",
]  # fmt: skip


def scan(name: str, output_format: str) -> tuple[subprocess.CompletedProcess, float]:
    # -P: never put the third-party checkout (cwd) on sys.path; corpus code is data.
    command = [
        sys.executable, "-P", "-m", "torchlight", "--no-config", "--no-baseline",
        "--select", ",".join(RULE_IDS), "--format", output_format, ".",
    ]  # fmt: skip
    start = time.perf_counter()
    try:
        result = subprocess.run(
            command,
            cwd=CHECKOUTS / name,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            env={"PYTHONPATH": str(REPO), "PATH": ""},
        )
    except subprocess.TimeoutExpired:
        result = subprocess.CompletedProcess(command, "timeout", "", "")
    return result, round(time.perf_counter() - start, 2)


def notebook_json_line(path: Path, cell: int, line: int) -> int | None:
    """Best effort: the raw .ipynb line holding a code cell's source line."""
    lines = code_cell_lines(path, cell)
    if not lines or line > len(lines):
        return None
    needle = json.dumps(lines[line - 1])[:-1]  # quoted, without the closing quote
    seen = 0
    raw = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    for number, text in enumerate(raw, 1):
        if '"cell_type": "code"' in text:
            seen += 1
        # nbformat writes cell_type after source in some exporters; accept both.
        if needle in text and seen in (cell, cell - 1):
            return number
    return None


def code_cell_lines(path: Path, cell: int) -> list[str]:
    try:
        cells = json.loads(path.read_text(encoding="utf-8-sig")).get("cells", [])
    except (ValueError, OSError):
        return []
    code = [c for c in cells if isinstance(c, dict) and c.get("cell_type") == "code"]
    if not 0 < cell <= len(code):
        return []
    source = code[cell - 1].get("source", "")
    return ("".join(source) if isinstance(source, list) else source).split("\n")


def context(path: Path, cell: int | None, line: int) -> str:
    # Databricks .py exports report physical file lines even with a cell number.
    notebook = cell and path.suffix == ".ipynb"
    lines = code_cell_lines(path, cell) if notebook else code_lines(path)
    low, high = max(line - 3, 0), min(line + 2, len(lines))
    return "\n".join(
        f"{'>' if n == line else ' '}{n:>5} | {lines[n - 1]}"
        for n in range(low + 1, high + 1)
    )


def finding_rows(repo: dict, report: dict) -> list[dict]:
    rows = []
    base = f"{repo['url']}/blob/{repo['sha']}"
    for finding in report["findings"]:
        path = CHECKOUTS / repo["name"] / finding["path"]
        cell, line = finding.get("cell"), finding["line"]
        key = f"{repo['name']}|{finding['path']}|{cell}|{line}|{finding['column']}"
        key += f"|{finding['rule_id']}"
        if cell is None or path.suffix != ".ipynb":
            permalink = f"{base}/{finding['path']}#L{line}"
        else:
            raw = notebook_json_line(path, cell, line)
            permalink = f"{base}/{finding['path']}" + (
                f"?plain=1#L{raw}" if raw else ""
            )
        rows.append(
            {
                "id": hashlib.sha1(key.encode()).hexdigest()[:10],
                "status": "current",
                "repo": repo["name"],
                "rule": finding["rule_id"],
                "file": finding["path"],
                "cell": "" if cell is None else cell,
                "line": line,
                "permalink": permalink,
                "message": finding["message"],
                "evidence": "; ".join(finding["evidence"]),
                "snippet": context(path, cell, line),
            }
        )
    return rows


def read_sheet(sheet: Path = SHEET) -> dict[str, dict]:
    if not sheet.exists():
        return {}
    with sheet.open(newline="", encoding="utf-8") as stream:
        return {row["id"]: row for row in csv.DictReader(stream)}


def write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream, columns, extrasaction="ignore", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    args = parser.parse_args(argv)
    sheet, results_path, out = SHEET, RESULTS, OUT
    if args.manifest.resolve() != MANIFEST.resolve():
        stem = args.manifest.stem
        sheet = SHEET.with_name(f"{stem}-findings.csv")
        results_path = RESULTS.with_name(f"{stem}-results.json")
        out = OUT / stem
    out.mkdir(parents=True, exist_ok=True)
    repos = load_manifest(args.manifest)
    results, rows = {}, []
    for repo in repos:
        name = repo["name"]
        if not (CHECKOUTS / name).is_dir():
            raise SystemExit(f"{name}: not fetched; run python -m scripts.fetch_corpus")
        result, seconds = scan(name, "json")
        sarif, _ = scan(name, "sarif")
        (out / f"{name}.json").write_text(result.stdout, encoding="utf-8")
        (out / f"{name}.sarif").write_text(sarif.stdout, encoding="utf-8")
        (out / f"{name}.stderr").write_text(result.stderr, encoding="utf-8")
        crashed = result.returncode not in (0, 1, 2) or "Traceback" in result.stderr
        report = (
            {"findings": [], "errors": []} if crashed else json.loads(result.stdout)
        )
        found = finding_rows(repo, report)
        rows += found
        results[name] = {
            "exit_code": result.returncode,
            "crashed": crashed,
            "seconds": seconds,
            "errors": report["errors"],
            "findings": dict(sorted(Counter(r["rule"] for r in found).items())),
        }
        print(
            f"{name:<28} exit={result.returncode!s:<7} {seconds:>6.2f}s "
            f"findings={len(found):<4} errors={len(report['errors'])}"
            + (" CRASH" if crashed else ""),
            flush=True,
        )

    previous = read_sheet(sheet)
    current = {row["id"] for row in rows}
    removed = [
        {**row, "status": "removed"}
        for row in previous.values()
        if row["id"] not in current
    ]
    for row in rows + removed:
        for column in ("label", "note"):
            row[column] = previous.get(row["id"], {}).get(column, "")
        if row["id"] in TRIAGE:
            pattern, label, confidence, reason = TRIAGE[row["id"]]
            flag = " [LOOK FIRST]" if row["id"] in LEAST_SURE else ""
            row.update(
                pattern=pattern,
                suggested_label=label,
                confidence=confidence,
                suggested_reason=reason + flag,
            )
    order = {name: index for index, name in enumerate(r["name"] for r in repos)}
    everything = sorted(
        rows + removed,
        key=lambda r: (
            r["rule"],
            order[r["repo"]],
            r["file"],
            r["cell"],
            int(r["line"]),
        ),
    )
    write_csv(sheet, everything, COLUMNS)
    write_csv(out / "findings-with-context.csv", everything, [*COLUMNS, "snippet"])

    totals = Counter(row["rule"] for row in rows)
    results_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "totals": {rule: totals.get(rule, 0) for rule in RULE_IDS},
                "repos": {
                    name: {k: v for k, v in data.items() if k != "seconds"}
                    for name, data in results.items()
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (out / "timings.json").write_text(
        json.dumps({n: d["seconds"] for n, d in results.items()}, indent=2) + "\n"
    )
    print("totals:", {rule: totals.get(rule, 0) for rule in RULE_IDS})
    print(f"removed since last sheet: {len(removed)}")
    untriaged = [row["id"] for row in rows if row["id"] not in TRIAGE]
    if untriaged:
        print(f"new findings without agent triage: {untriaged}")
    return 1 if any(r["crashed"] for r in results.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
