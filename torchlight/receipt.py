# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""The Spark Receipt: a pre-run tally of a flow, plus one "cache this" tip.

The tip is found by simulation, not by guessing: each candidate DataFrame is
cached in a copy of the graph, just before the first run that needs it, and the
flow is counted again with `FlowGraph.stats()`. Everything is an upper bound,
since Spark may reuse work that the source order does not show.
"""

from dataclasses import dataclass, field, replace

from torchlight.flow import FlowGraph, FlowNode

SKIPPED_KINDS = {"run", "output", "unknown"}
MAX_LISTED = 4


@dataclass
class Tip:
    node: int
    name: str
    line: int
    cell: int | None
    run: str
    run_line: int
    run_cell: int | None
    reads_saved: int
    saved_by_input: list[tuple[str, int]]
    shuffles_saved: int


@dataclass
class Receipt:
    reads: list[tuple[str, int]]
    shuffles: int  # times a shuffle step is run, counting repeats
    shuffle_steps: int  # shuffle steps written in the code
    runs: int
    loop_runs: int
    tip: Tip | None = field(default=None)


def display_name(node: FlowNode) -> str:
    return node.names[-1] if node.names else node.label


def shuffles_run(graph: FlowGraph, recomputed: dict[int, int]) -> int:
    return sum(
        recomputed.get(node.id, 0)
        for node in graph.nodes.values()
        if node.kind == "shuffle"
    )


def ancestors(graph: FlowGraph, start: int) -> set[int]:
    seen, stack = set(), [start]
    while stack:
        current = stack.pop()
        if current not in seen:
            seen.add(current)
            stack.extend(graph.nodes[current].parents)
    return seen


def find_tip(graph: FlowGraph) -> Tip | None:
    nodes = graph.nodes
    base = graph.stats()
    runs = sorted(node.id for node in nodes.values() if node.runs)
    above = {run: ancestors(graph, run) for run in runs}
    depth: dict[int, int] = {}
    for node in nodes.values():
        depth[node.id] = 1 + max((depth.get(p, 0) for p in node.parents), default=0)
    shuffles_before = shuffles_run(graph, base.recomputed)
    best_key, best = None, None
    for node in nodes.values():
        if (
            node.kind in SKIPPED_KINDS
            or node.cache_seq is not None
            or base.recomputed.get(node.id, 0) < 2
        ):
            continue
        needing = [run for run in runs if node.id in above[run] and run != node.id]
        # A loop repeats work in ways the source order does not count.
        if node.in_loop or any(nodes[run].in_loop for run in needing):
            continue
        # Cached just before the first run that needs it: the best case.
        cached = replace(node, cache_seq=needing[0] - 1)
        trial = replace(graph, nodes={**nodes, node.id: cached})
        after = trial.stats()
        reads_saved = sum(base.reads.values()) - sum(after.reads.values())
        if reads_saved <= 0:
            continue
        shuffles_saved = shuffles_before - shuffles_run(trial, after.recomputed)
        # Most reads saved, then most shuffles, then the node nearest the runs.
        key = (reads_saved, shuffles_saved, depth[node.id], -node.id)
        if best_key is None or key > best_key:
            best_key = key
            first = nodes[needing[0]]
            saved = [
                (display_name(nodes[i]), base.reads[i] - after.reads.get(i, 0))
                for i in sorted(base.reads)
                if base.reads[i] > after.reads.get(i, 0)
            ]
            run_label = "the write" if first.kind == "output" else first.label
            best = Tip(
                node=node.id,
                name=display_name(node),
                line=node.end_line,
                cell=node.location.cell,
                run=run_label.split(" →")[0],
                run_line=first.location.line,
                run_cell=first.location.cell,
                reads_saved=reads_saved,
                saved_by_input=saved,
                shuffles_saved=shuffles_saved,
            )
    return best


def receipt(graph: FlowGraph) -> Receipt | None:
    """The tally and tip for a flow, or None when nothing in it runs Spark."""
    stats = graph.stats()
    if not stats.runs:
        return None
    return Receipt(
        reads=[
            (display_name(graph.nodes[i]), count)
            for i, count in sorted(stats.reads.items())
        ],
        shuffles=shuffles_run(graph, stats.recomputed),
        shuffle_steps=stats.shuffles,
        runs=stats.runs,
        loop_runs=stats.loop_runs,
        tip=find_tip(graph),
    )


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def place(cell: int | None, line: int) -> str:
    return f"cell {cell} L{line}" if cell is not None else f"L{line}"


def receipt_lines(graph: FlowGraph) -> list[str]:
    """Plain text lines (with × and ·, which ASCII output translates)."""
    found = receipt(graph)
    if found is None:
        return []
    parts = []
    if found.reads and all(count == 1 for _, count in found.reads):
        parts.append("each input read once")
    elif found.reads:
        shown = [f"{name} {count}×" for name, count in found.reads[:MAX_LISTED]]
        if len(found.reads) > MAX_LISTED:
            shown.append(f"+{len(found.reads) - MAX_LISTED} more")
        parts.append("reads " + ", ".join(shown))
    if found.shuffle_steps:
        shuffles = f"shuffles {found.shuffles}×"
        if found.shuffles != found.shuffle_steps:
            shuffles += f" ({found.shuffle_steps} in the code)"
        parts.append(shuffles)
    runs = plural(found.runs, "run")
    if found.loop_runs:
        runs += f" ({found.loop_runs} in a loop, counted once)"
    parts.append(runs)
    lines = ["Receipt: " + " · ".join(parts)]
    if tip := found.tip:
        by_input = ", ".join(f"{name} {count}×" for name, count in tip.saved_by_input)
        line = (
            f"Tip: cache `{tip.name}` after {place(tip.cell, tip.line)} "
            f"(before {tip.run} at {place(tip.run_cell, tip.run_line)}) — "
            f"saves up to {plural(tip.reads_saved, 'read')} ({by_input})"
        )
        if tip.shuffles_saved:
            line += f" and {plural(tip.shuffles_saved, 'repeated shuffle')}"
        lines.append(line + ".")
    return lines
