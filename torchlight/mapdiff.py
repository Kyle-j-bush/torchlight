# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""Compare two pipeline maps, keeping source positions out of node identity."""

import argparse
import sys
from collections import defaultdict, deque
from dataclasses import replace
from pathlib import Path

from torchlight import maps
from torchlight.config import Config
from torchlight.files import IGNORED_DIRS, SOURCE_SUFFIXES
from torchlight.flow import FlowGraph, FlowStats, record_file, record_source
from torchlight.git import GitComparison, GitError

STYLES = {
    "added": "fill:#dafbe1,stroke:#1a7f37,color:#113b20,stroke-width:3px",
    "removed": "fill:#ffebe9,stroke:#cf222e,color:#67060c,stroke-dasharray:5 3",
}


def aligned_boxes(before: FlowGraph, after: FlowGraph):
    """Match each operation once, using ancestry only to break ties."""
    shapes: dict[tuple, int] = {}

    def keys(graph: FlowGraph):
        # Appending .distinct() moves the binding to the last call in a chain.
        names = {}
        for node in reversed(graph.nodes.values()):
            if node.names:
                names[node.id] = node.names[0]
            if node.id in names and node.kind in {"step", "shuffle"} and node.parents:
                names[node.parents[0]] = names[node.id]
        own, ancestry = {}, {}
        for node in graph.nodes.values():
            own[node.id] = (
                node.kind,
                node.label,
                names.get(node.id),
                node.scope,
                node.in_loop,
            )
            key = own[node.id], tuple(ancestry[p] for p in node.parents)
            ancestry[node.id] = shapes.setdefault(key, len(shapes))
        return ancestry, own

    # Reserve exact matches before pairing the rest in occurrence order.
    remap, used = {}, set()
    for left, right in zip(keys(before), keys(after), strict=True):
        candidates = defaultdict(deque)
        for node, key in left.items():
            if node not in used:
                candidates[key].append(node)
        for node, key in right.items():
            if node not in remap and candidates.get(key):
                remap[node] = candidates[key].popleft()
                used.add(remap[node])

    old = {box.id: box for box in maps.boxes(before, collapse=False)}
    new = {}
    offset = max(old, default=0)
    for box in maps.boxes(after, collapse=False):
        box.id = remap.setdefault(box.id, offset + box.id)
        box.parents = [remap[p] for p in box.parents]
        new[box.id] = box
    return old, new


def cache_calls(graph: FlowGraph, boxes: dict[int, maps.Box]):
    calls = {}
    for box in boxes.values():
        if call := graph.nodes[box.members[0]].cache_call:
            method, location = call
            where = maps.location_text(
                replace(box, location=location, end_line=location.line)
            )
            calls[box.id, method] = f"{method}: {box.name or box.labels[0]} at {where}"
    return calls


def headline(before: FlowStats, after: FlowStats) -> str:
    parts = []
    for label, field in (
        ("inputs", "inputs"),
        ("outputs", "outputs"),
        ("shuffles", "shuffles"),
        ("runs", "runs"),
        ("runs in a loop", "loop_runs"),
        ("unknowns", "unknown"),
        ("inputs read up to", "max_reads"),
    ):
        old, new = getattr(before, field), getattr(after, field)
        if old != new:
            unit = "×" if field == "max_reads" else ""
            parts.append(f"{label} {old}{unit} → {new}{unit}")
    return " · ".join(parts)


def render(before: FlowGraph, after: FlowGraph, args: argparse.Namespace) -> str:
    old, new = aligned_boxes(before, after)
    added = [box for key, box in new.items() if key not in old]
    removed = [box for key, box in old.items() if key not in new]
    delta = headline(before.stats(), after.stats())
    path = " ".join(after.path.splitlines())
    text = args.format == "text"
    paint = maps.Painter(text and maps.use_color(args.color))
    groups = {
        kind: [] for kind in ("input", "shuffle", "run", "output", "cache", "step")
    }
    for sign, boxes in (("+", added), ("-", removed)):
        for box in boxes:
            label = maps.box_text(replace(box, cached=False), maps.UNICODE, paint)
            group = groups.get(box.kind, groups["step"])
            group.append(f"{sign} {box.kind}: {label} at {maps.location_text(box)}")
    left, right = cache_calls(before, old), cache_calls(after, new)
    for sign, calls, other in (("+", right, left), ("-", left, right)):
        for key, label in calls.items():
            if key not in other:
                groups["cache"].append(f"{sign} {label}")
    changes = [line for group in groups.values() for line in group]
    if not changes and not delta:
        for key, box in new.items():
            if box.kind == "input" and box.reads != old[key].reads:
                changes.append(
                    f"reads: {box.name or box.labels[0]} {old[key].reads}× → {box.reads}×"
                )
    if len(changes) > 8:
        changes = [*changes[:8], f"… {len(changes) - 8} more"]
    if not delta and not changes:
        prefix = "%% " if args.format == "mermaid" else ""
        return f"{prefix}{path}: no structural changes"
    delta = delta or "Flow changed"
    if text:
        lines = [f"{paint(path, 'bold')}  {delta}", *("  " + c for c in changes)]
        output = "\n".join(lines)
        if args.ascii or not maps.can_encode("".join(maps.UNICODE.values())):
            output = output.translate(maps.ASCII_TEXT).replace("–", "-")
        return output

    items = list(new.values())
    notes = maps.recompute_notes(items)
    styles = []
    for boxes, sign, name in ((added, "+", "added"), (removed, "-", "removed")):
        if boxes:
            for box in boxes:
                box.labels[0] = f"{sign} {box.labels[0]}"
            nodes = ",".join(f"n{box.id}" for box in boxes)
            styles.append(f"  classDef {name} {STYLES[name]}")
            styles.append(f"  class {nodes} {name}")
    heading = f"{path} · {delta}" if args.format == "mermaid" else None
    diagram = maps.mermaid_diagram(items + removed, notes, heading)
    diagram = "\n".join([diagram, *styles])
    if args.format == "mermaid":
        return "\n".join([diagram, *("%% " + c for c in changes)])
    details = "\n".join("    " + c for c in changes)
    return f"#### `{path}`\n\n**{delta}**\n\n{details}\n\n```mermaid\n{diagram}\n```"


def changed_files(git: GitComparison, config: Config, path: Path):
    """Select Git paths, including files whose whole directory was deleted."""
    name = git.name(path)
    if config.is_excluded(path):
        return
    if path.is_file() or (name in git.deleted and not path.exists()):
        if path.suffix not in SOURCE_SUFFIXES:
            raise ValueError("unsupported file type (expected .py or .ipynb)")
        if name in git.changes or name in git.removed:
            yield name, path
        return
    root = Path(name)
    found = path.is_dir()
    for name in sorted(git.changes.keys() | git.removed.keys()):
        candidate = Path(name)
        if not candidate.is_relative_to(root):
            continue
        found = True
        relative = candidate.relative_to(root)
        if candidate.suffix not in SOURCE_SUFFIXES or IGNORED_DIRS.intersection(
            relative.parts[:-1]
        ):
            continue
        file = path / relative
        if not config.is_excluded(file):
            yield name, file
    if not found:
        raise ValueError("no such file or directory")


def snapshots(git: GitComparison, config: Config, name: str, file: Path):
    before = after = FlowGraph(str(file))
    errors = []
    try:
        git.name(file)
    except GitError as exc:
        return before, after, [f"{file}: {exc}"]
    previous = git.removed.get(name) or git.changes[name]
    if previous is not None:
        path = git.root / previous.name
        if path.suffix in SOURCE_SUFFIXES and not config.is_excluded(path):
            try:
                source = git.previous_source(name).decode("utf-8-sig")
                source = source.replace("\r\n", "\n").replace("\r", "\n")
                before, base_errors = record_source(
                    source, previous.name, config.assume_sessions
                )
            except (GitError, UnicodeError) as exc:
                base_errors = [f"{previous.name}: {exc}"]
            errors.extend(f"Git base {git.base[:12]}: {error}" for error in base_errors)
    if name in git.changes:
        after, current_errors = record_file(file, config.assume_sessions)
        errors.extend(current_errors)
    return before, after, errors


def main(args: argparse.Namespace, config: Config) -> int:
    try:
        git = GitComparison.from_ref(config.root, args.changed_from)
    except GitError as exc:
        print(f"torchlight: Git comparison error: {exc}", file=sys.stderr)
        return 2
    seen = set()
    outputs, errors = [], []
    for path in args.paths:
        try:
            for name, file in changed_files(git, config, path):
                if name in seen:
                    continue
                seen.add(name)
                before, after, problems = snapshots(git, config, name, file)
                if problems:
                    errors.extend(problems)
                elif before.nodes or after.nodes:
                    outputs.append(render(before, after, args))
        except (OSError, ValueError) as exc:
            errors.append(f"{path}: {exc}")
    if outputs:
        print("\n\n".join(outputs))
    elif not errors:
        prefix = "%% " if args.format == "mermaid" else ""
        print(f"{prefix}No structural changes.")
    for error in errors:
        print(f"torchlight: {error}", file=sys.stderr)
    return 2 if errors else 0
