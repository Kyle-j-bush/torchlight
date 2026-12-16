# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""Fetch the real-world corpus at pinned commits into corpus/repos/ (gitignored).

Third-party code is data: it is checked out, never imported or executed. The
checkout is sparse (.py, .ipynb and license files only), has no hooks, writes
symlinks as plain files, and skips Git LFS smudging.

    python -m scripts.fetch_corpus            # fetch / verify every repo
    python -m scripts.fetch_corpus --stats    # print file and PySpark line counts
    python -m scripts.fetch_corpus --manifest corpus/heldout.yaml --stats

Every corpus/*.yaml manifest checks out into the same corpus/repos/, so repo
names and URLs must be unique across all of them; duplicates fail before fetching.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from torchlight.files import iter_source_files

REPO = Path(__file__).resolve().parents[1]
MANIFEST = REPO / "corpus" / "manifest.yaml"
CHECKOUTS = REPO / "corpus" / "repos"
SPARSE = ["*.py", "*.ipynb", "LICENSE*", "LICENCE*", "COPYING*", "NOTICE*"]
FIELDS = {
    "name",
    "url",
    "license",
    "sha",
    "committed",
    "kind",
    "notes",
    "files",
    "notebooks",
    "pyspark_files",
    "pyspark_lines",
}
SPARK = re.compile(
    r"pyspark|SparkSession|sparkContext|\bspark\.|"
    r"^# Databricks notebook source|\.toDF\(|\.createDataFrame\(",
    re.MULTILINE,
)


def load_manifest(path: Path = MANIFEST) -> list[dict]:
    """Read the manifest's strict YAML subset: a `repos:` list of flat mappings."""
    repos: list[dict] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split(" #", 1)[0].rstrip()
        if not line or line.lstrip().startswith("#") or line == "repos:":
            continue
        match = re.fullmatch(r"  (- |  )([a-z_]+): (.+)", line)
        if not match:
            raise ValueError(f"{path}:{number}: unsupported manifest syntax")
        start, key, value = match.groups()
        if start == "- ":
            repos.append({})
        if not repos or key not in FIELDS or key in repos[-1]:
            raise ValueError(f"{path}:{number}: unexpected key {key!r}")
        value = value.strip('"')
        repos[-1][key] = int(value) if value.isdigit() else value
    for repo in repos:
        missing = {"name", "url", "license", "sha"} - repo.keys()
        if missing or not re.fullmatch(r"[0-9a-f]{40}", repo["sha"]):
            raise ValueError(f"{repo.get('name')}: missing {missing} or bad sha")
    return repos


def check_disjoint(path: Path) -> None:
    """All corpus/*.yaml manifests share corpus/repos/: names and URLs must be unique."""
    seen: dict[str, Path] = {}
    for manifest in sorted({path.resolve(), *MANIFEST.parent.glob("*.yaml")}):
        for repo in load_manifest(manifest):
            url = repo["url"].lower().removesuffix(".git").rstrip("/")
            for key in (repo["name"], url):
                if key in seen:
                    raise SystemExit(f"{key!r} is in both {seen[key]} and {manifest}")
                seen[key] = manifest


def git(*args: str, cwd: Path) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", *args],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def fetch(repo: dict) -> Path:
    dest = CHECKOUTS / repo["name"]
    if (dest / ".git").exists():
        try:
            if git("rev-parse", "HEAD", cwd=dest) == repo["sha"]:
                return dest
        except subprocess.CalledProcessError:
            pass
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    git("init", "-q", "--template=", cwd=dest)
    git("config", "core.symlinks", "false", cwd=dest)
    git("remote", "add", "origin", repo["url"], cwd=dest)
    git("sparse-checkout", "set", "--no-cone", *SPARSE, cwd=dest)
    git(
        "fetch",
        "-q",
        "--depth=1",
        "--filter=blob:none",
        "origin",
        repo["sha"],
        cwd=dest,
    )
    git("checkout", "-q", "--detach", "FETCH_HEAD", cwd=dest)
    if git("rev-parse", "HEAD", cwd=dest) != repo["sha"]:
        raise RuntimeError(f"{repo['name']}: checkout does not match pinned sha")
    return dest


def code_lines(path: Path) -> list[str]:
    """Source lines, or code-cell lines for a notebook (outputs never counted)."""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix != ".ipynb":
        return text.splitlines()
    try:
        cells = json.loads(text).get("cells", [])
    except (ValueError, AttributeError):
        return []
    lines = []
    for cell in cells:
        if isinstance(cell, dict) and cell.get("cell_type") == "code":
            source = cell.get("source", "")
            lines += ("".join(source) if isinstance(source, list) else source).split(
                "\n"
            )
    return lines


def stats(root: Path) -> dict:
    files = pyspark_files = pyspark_lines = notebooks = 0
    for path in iter_source_files(root):
        files += 1
        notebooks += path.suffix == ".ipynb"
        lines = code_lines(path)
        if SPARK.search("\n".join(lines)):
            pyspark_files += 1
            pyspark_lines += sum(1 for line in lines if line.strip())
    return {
        "files": files,
        "notebooks": notebooks,
        "pyspark_files": pyspark_files,
        "pyspark_lines": pyspark_lines,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--stats", action="store_true", help="print size counts")
    parser.add_argument("names", nargs="*", help="only these repo names")
    args = parser.parse_args(argv)
    check_disjoint(args.manifest)
    repos = [
        r
        for r in load_manifest(args.manifest)
        if not args.names or r["name"] in args.names
    ]
    for repo in repos:
        dest = fetch(repo)
        line = f"{repo['name']:<28} {repo['sha'][:12]}"
        if args.stats:
            line += " " + json.dumps(stats(dest))
        print(line, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
