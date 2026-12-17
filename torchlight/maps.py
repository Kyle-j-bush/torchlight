# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""`torchlight map`: draw what a PySpark file asks Spark to do, without running it.

The map describes code; it never reports findings. Text output is a lane graph
for terminals, Mermaid output renders on GitHub, and Markdown wraps Mermaid with
the headline for pull request comments and job summaries.
"""

import argparse
import os
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

from torchlight.config import ConfigError, load_config
from torchlight.files import SOURCE_SUFFIXES, iter_source_files
from torchlight.flow import FlowGraph, FlowNode, FlowStats, record_file, shorten
from torchlight.receipt import receipt_lines

UNICODE = {
    "input": "●",
    "source": "◌",
    "unknown": "?",
    "step": "○",
    "shuffle": "⇄",
    "run": "▶",
    "output": "■",
    "merge": "◇",
    "line": "│",
    "dash": "─",
    "tee": "├",
    "rtee": "┤",
    "cross": "┼",
    "split_end": "┐",
    "split_start": "┌",
    "split_mid": "┬",
    "merge_end": "┘",
    "merge_start": "└",
    "merge_mid": "┴",
    "arrow": "→",
    "times": "×",
    "warn": "⚠",
    "again": "↻",
    "dot": "·",
    "range": "–",
}
ASCII = {
    **{key: "+" for key in UNICODE},
    "input": "@",
    "source": "~",
    "unknown": "?",
    "step": "o",
    "shuffle": "x",
    "run": ">",
    "output": "#",
    "merge": "+",
    "line": "|",
    "dash": "-",
    "arrow": "->",
    "times": "x",
    "warn": "!",
    "again": "*",
    "dot": "-",
    "range": "-",
}
LEGEND = (
    ("input", "read"),
    ("step", "step"),
    ("shuffle", "shuffle (rows move between machines)"),
    ("run", "Spark runs"),
    ("output", "write"),
    ("source", "handed in"),
    ("unknown", "not followed"),
    ("merge", "either branch"),
)
COLORS = {
    "input": "36",
    "source": "36",
    "unknown": "35",
    "shuffle": "33",
    "run": "32",
    "output": "32",
    "merge": "34",
    "warn": "31",
    "note": "33",
    "dim": "2",
    "bold": "1",
}


@dataclass
class Box:
    """A displayed node: one recorded step, or a straight run of simple steps."""

    id: int
    kind: str
    labels: list[str]
    location: object
    end_line: int
    parents: list[int] = field(default_factory=list)
    name: str = ""
    scope: str | None = None
    cached: bool = False
    warning: str | None = None
    in_loop: bool = False
    runs: bool = False
    reads: int = 0
    recomputed: int = 0
    members: list[int] = field(default_factory=list)


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def headline(stats: FlowStats, glyphs: dict[str, str] = UNICODE) -> str:
    arrow, times, dot = glyphs["arrow"], glyphs["times"], glyphs["dot"]
    parts = [
        f"{plural(stats.inputs, 'input')} {arrow} {plural(stats.outputs, 'output')}",
        plural(stats.shuffles, "shuffle"),
    ]
    runs = plural(stats.runs, "run")
    if stats.loop_runs:
        runs += f" ({stats.loop_runs} in a loop)"
    parts.append(runs if stats.runs else "nothing runs Spark")
    if stats.max_reads > 1:
        parts.append(f"inputs read up to {stats.max_reads}{times}")
    elif stats.inputs and stats.runs:
        parts.append("each input read once")
    if stats.unknown:
        parts.append(f"{plural(stats.unknown, 'unknown')} ({glyphs['unknown']})")
    return f" {dot} ".join(parts)


def location_text(box: Box | FlowNode, glyphs: dict[str, str] = UNICODE) -> str:
    location = box.location
    prefix = f"cell {location.cell} " if location.cell is not None else ""
    lines = f"L{location.line}"
    if box.end_line > location.line:
        lines += f"{glyphs['range']}{box.end_line}"
    return prefix + lines


def boxes(
    graph: FlowGraph,
    *,
    collapse: bool = True,
    highlights: dict[int, str] | None = None,
) -> list[Box]:
    """Collapse straight runs of simple steps into one box, in recorded order."""
    stats = graph.stats()
    children = graph.children()
    result: dict[int, Box] = {}
    owner: dict[int, int] = {}
    highlights = highlights or {}
    for node in graph.nodes.values():
        parents = list(dict.fromkeys(owner[p] for p in node.parents))
        if (
            collapse
            and node.kind == "step"
            and len(node.parents) == 1
            and (previous := result.get(owner[node.parents[0]]))
            and previous.kind == "step"
            and previous.members[-1] == node.parents[0]
            and children[node.parents[0]] == [node.id]
            and not previous.cached
            and node.location.cell == previous.location.cell
            and highlights.get(node.id) == highlights.get(previous.id)
        ):
            previous.labels.append(node.label)
            previous.members.append(node.id)
            previous.end_line = max(previous.end_line, node.end_line)
            previous.name = node.names[-1] if node.names else previous.name
            previous.cached = node.cache_seq is not None
            previous.warning = previous.warning or node.warning
            previous.in_loop = previous.in_loop or node.in_loop
            previous.recomputed = stats.recomputed.get(node.id, 0)
            owner[node.id] = previous.id
            continue
        owner[node.id] = node.id
        result[node.id] = Box(
            id=node.id,
            kind=node.kind,
            labels=[node.label],
            location=node.location,
            end_line=node.end_line,
            parents=parents,
            name=node.names[-1] if node.names else "",
            scope=node.scope,
            cached=node.cache_seq is not None,
            warning=node.warning,
            in_loop=node.in_loop,
            runs=node.runs,
            reads=stats.reads.get(node.id, 0),
            recomputed=stats.recomputed.get(node.id, 0),
            members=[node.id],
        )
    return list(result.values())


def components(items: list[Box]) -> list[list[Box]]:
    """Unconnected parts of the flow, such as separate functions, in order."""
    group = {box.id: box.id for box in items}

    def find(item: int) -> int:
        while group[item] != item:
            group[item] = group[group[item]]
            item = group[item]
        return item

    for box in items:
        for parent in box.parents:
            group[find(box.id)] = find(parent)
    parts: dict[int, list[Box]] = {}
    for box in items:
        parts.setdefault(find(box.id), []).append(box)
    return sorted(parts.values(), key=lambda part: part[0].id)


def recompute_notes(items: list[Box]) -> dict[int, int]:
    """Where a shared, uncached DataFrame is recomputed by several runs.

    Only the lowest such box in each chain is annotated, to keep maps quiet.
    """
    children: dict[int, list[Box]] = {box.id: [] for box in items}
    for box in items:
        for parent in box.parents:
            children[parent].append(box)
    notes = {}
    for box in items:
        if box.kind in {"run", "output", "input"} or box.recomputed < 2:
            continue
        if len(children[box.id]) < 2:
            continue
        notes[box.id] = box.recomputed
    return notes


class Painter:
    def __init__(self, color: bool):
        self.color = color

    def __call__(self, text: str, style: str | None) -> str:
        if not self.color or not style or not text:
            return text
        return f"\033[{COLORS[style]}m{text}\033[0m"


ASCII_TEXT = str.maketrans(
    {"→": "->", "…": "...", "×": "x", "⚠": "!", "·": "-", "—": "-"}
)


def box_text(box: Box, glyphs: dict[str, str], paint: Painter) -> str:
    dot = glyphs["dot"]
    if glyphs is ASCII:
        box = replace(box, labels=[label.translate(ASCII_TEXT) for label in box.labels])
    label = f" {dot} ".join(box.labels)
    if len(box.labels) > 3:
        label = f" {dot} ".join([*box.labels[:2], f"+{len(box.labels) - 2} more"])
    label = shorten(label, 56)
    style = box.kind if box.kind in COLORS else None
    text = paint(label, style)
    if box.name and box.kind not in {"run", "output"}:
        text = f"{paint(box.name, 'bold')} = {text}"
    extras = []
    if box.reads > 1:
        extras.append(paint(f"read {box.reads}{glyphs['times']}", "note"))
    if box.cached:
        extras.append("cached")
    if box.warning:
        extras.append(paint(f"{glyphs['warn']} {box.warning}", "warn"))
    if box.in_loop and box.runs:
        extras.append(paint("in a loop", "note"))
    return f" {dot} ".join([text, *extras])


def visible_length(text: str) -> int:
    length, escape = 0, False
    for character in text:
        if character == "\033":
            escape = True
        elif escape:
            escape = character != "m"
        else:
            length += 1
    return length


def lane_rows(
    items: list[Box], glyphs: dict[str, str], paint: Painter
) -> list[tuple[str, str, str]]:
    """(graph, text, location) rows: one per box, plus branch and join rows.

    Each lane carries one box's output down to the boxes still waiting for it.
    The last box to use an output continues straight down its lane; earlier
    users branch off to the right, which keeps the main line on the left.
    """
    children: dict[int, list[int]] = {box.id: [] for box in items}
    for box in items:
        for parent in box.parents:
            children[parent].append(box.id)
    notes = recompute_notes(items)
    # lanes[i] = [owner box id, ids of boxes still waiting for it], or None.
    lanes: list[list | None] = []
    rows: list[tuple[str, str, str]] = []

    def draw(marks: dict[int, str], span: tuple[int, int] | None = None) -> str:
        cells = []
        for index, lane in enumerate(lanes):
            inside = span is not None and span[0] < index < span[1]
            mark = marks.get(index)
            if mark is None:
                if lane is not None:
                    mark = glyphs["cross"] if inside else glyphs["line"]
                else:
                    mark = glyphs["dash"] if inside else " "
            joined = span is not None and span[0] <= index < span[1]
            cells.append(mark + (glyphs["dash"] if joined else " "))
        return "".join(cells).rstrip()

    def gather(column: int, new: bool, going: list[int], ending: list[int]):
        """One row joining every input lane of a box into its column."""
        low = min(column, *going, *ending)
        high = max(column, *going, *ending)

        def side(index: int, left: str, middle: str, right: str) -> str:
            return left if index == low else (right if index == high else middle)

        marks = {}
        for index in going:
            marks[index] = side(index, glyphs["tee"], glyphs["cross"], glyphs["rtee"])
        for index in ending:
            marks[index] = side(
                index, glyphs["merge_start"], glyphs["merge_mid"], glyphs["merge_end"]
            )
        if new:
            marks[column] = side(
                column, glyphs["split_start"], glyphs["split_mid"], glyphs["split_end"]
            )
        else:
            marks[column] = side(column, glyphs["tee"], glyphs["cross"], glyphs["rtee"])
        rows.append((paint(draw(marks, (low, high)), "dim"), "", ""))

    def free_lane(after: int = -1) -> int:
        for index, lane in enumerate(lanes):
            if lane is None and index > after:
                return index
        lanes.append(None)
        return len(lanes) - 1

    for box in items:
        sources = [
            next(i for i, lane in enumerate(lanes) if lane and lane[0] == parent)
            for parent in dict.fromkeys(box.parents)
        ]
        # Lanes used for the last time end here; the others branch off.
        ending = sorted(i for i in sources if lanes[i][1] == [box.id])
        going = [i for i in sources if i not in ending]
        for index in going:
            lanes[index][1].remove(box.id)
        if ending:
            column = ending[0]
        elif going:
            column = free_lane(min(going))
        else:
            column = free_lane()
        if len(sources) > 1 or going:
            gather(column, not ending, going, ending[1:])
        for index in ending:
            lanes[index] = None
        style = box.kind if box.kind in COLORS else None
        marks = draw({column: "\0"}).split("\0")
        before = marks[0]
        after = marks[1] if len(marks) > 1 else ""
        rows.append(
            (
                paint(before, "dim")
                + paint(glyphs[box.kind], style)
                + paint(after, "dim"),
                box_text(box, glyphs, paint),
                paint(location_text(box, glyphs), "dim"),
            )
        )
        if children[box.id]:
            lanes[column] = [box.id, list(children[box.id])]
        while lanes and lanes[-1] is None:
            lanes.pop()
        if box.id in notes:
            rows.append(
                (
                    paint(draw({}), "dim"),
                    paint(
                        f"{glyphs['again']} recomputed by each of "
                        f"{notes[box.id]} runs (not cached)",
                        "note",
                    ),
                    "",
                )
            )
    return rows


def render_text(
    graph: FlowGraph, *, color: bool = False, ascii_only: bool = False
) -> str:
    glyphs = ASCII if ascii_only else UNICODE
    paint = Painter(color)
    items = boxes(graph)
    stats = graph.stats()
    out = [f"{paint(graph.path, 'bold')}  {headline(stats, glyphs)}"]
    for line in receipt_lines(graph):
        out.append("  " + (line.translate(ASCII_TEXT) if ascii_only else line))
    out.append("")
    for index, part in enumerate(components(items)):
        if index:
            out.append("")
        scopes = {box.scope for box in part}
        if len(scopes) == 1 and (scope := scopes.pop()) is not None:
            out.append(paint(f"in {scope}():", "dim"))
        rows = lane_rows(part, glyphs, paint)
        graph_width = max(visible_length(row[0]) for row in rows)
        text_width = (
            max(visible_length(row[1]) for row in rows if row[2])
            if any(row[2] for row in rows)
            else 0
        )
        for graph_text, text, where in rows:
            line = "  " + graph_text + " " * (graph_width - visible_length(graph_text))
            if text:
                line += "  " + text
            if where:
                line += " " * (text_width - visible_length(text)) + "   " + where
            out.append(line.rstrip())
    used = {box.kind for box in items}
    legend = [
        f"{paint(glyphs[kind], kind if kind in COLORS else None)} {words}"
        for kind, words in LEGEND
        if kind in used
    ]
    out.append("")
    line = ""
    for entry in legend:
        if line and visible_length(line) + visible_length(entry) > 78:
            out.append("  " + line)
            line = ""
        line += ("   " if line else "") + entry
    out.append("  " + line)
    if stats.max_reads > 1:
        busiest = min(n for n in stats.reads if stats.reads[n] == stats.max_reads)
        node = graph.nodes[busiest]
        name = node.names[0] if node.names else node.label
        if ascii_only:
            name = name.translate(ASCII_TEXT)
        out.append(
            f"  Each {glyphs['run']} redoes the steps above it that are not cached,"
            f" so {name} is read up to {stats.max_reads} times."
        )
    return "\n".join(out)


def mermaid_escape(text: str) -> str:
    return (
        text.replace("&", "#amp;")
        .replace('"', "#quot;")
        .replace("<", "#lt;")
        .replace(">", "#gt;")
    )


MERMAID_SHAPES = {
    "input": ('[("', '")]'),
    "source": ('[("', '")]'),
    "unknown": ('["', '"]'),
    "step": ('["', '"]'),
    "shuffle": ('{{"', '"}}'),
    "run": ('(["', '"])'),
    "output": ('[/"', '"/]'),
    "merge": ('{"', '"}'),
}
MERMAID_CLASSES = {
    "input": "fill:#e6f0fb,stroke:#2f6fb3,color:#0b2a4a",
    "source": "fill:#ffffff,stroke:#2f6fb3,color:#0b2a4a,stroke-dasharray:4 3",
    "step": "fill:#f6f8fa,stroke:#8c959f,color:#24292f",
    "shuffle": "fill:#fff4d6,stroke:#c99a06,color:#3d2e00",
    "run": "fill:#e6f4ea,stroke:#2f8a4a,color:#0f3d1e",
    "output": "fill:#d6f0de,stroke:#1f7a3a,color:#0f3d1e,stroke-width:2px",
    "unknown": "fill:#ffffff,stroke:#8c959f,color:#57606a,stroke-dasharray:4 3",
    "merge": "fill:#eef1ff,stroke:#5865c9,color:#1f2766",
    "note": "fill:#fff8e6,stroke:#c99a06,color:#3d2e00,stroke-dasharray:4 3",
    "touched": "fill:#ffdfa6,stroke:#9a5b00,color:#362000,stroke-width:3px",
    "downstream": "fill:#ddedff,stroke:#2f6fb3,color:#0b2a4a,stroke-dasharray:4 3",
}


def render_mermaid(
    graph: FlowGraph, *, title: bool = True, highlights: dict[int, str] | None = None
) -> str:
    items = boxes(graph, highlights=highlights)
    heading = f"{graph.path} · {headline(graph.stats())}" if title else None
    return mermaid_diagram(
        items, recompute_notes(items), heading, highlights=highlights
    )


def mermaid_diagram(
    items: list[Box],
    notes: dict[int, int],
    heading: str | None = None,
    *,
    highlights: dict[int, str] | None = None,
) -> str:
    highlights = highlights or {}
    lines = []
    if heading:
        heading = heading.replace('"', "'")
        lines += ["---", f'title: "{heading}"', "---"]
    lines.append("flowchart TD")
    by_scope: dict[str | None, list] = {}
    for box in items:
        by_scope.setdefault(box.scope, []).append(box)

    def node_line(box) -> str:
        label = " · ".join(box.labels)
        if len(box.labels) > 3:
            label = " · ".join([*box.labels[:2], f"+{len(box.labels) - 2} more"])
        text = shorten(label, 56)
        if box.name and box.kind not in {"run", "output"}:
            text = f"<b>{mermaid_escape(box.name)}</b><br/>{mermaid_escape(text)}"
        else:
            text = mermaid_escape(text)
        extras = [location_text(box)]
        if box.reads > 1:
            extras.append(f"read {box.reads}×")
        if box.cached:
            extras.append("cached")
        if box.warning:
            extras.append(f"⚠ {box.warning}")
        if box.in_loop and box.runs:
            extras.append("in a loop")
        if box.id in notes:
            extras.append(f"recomputed by {notes[box.id]} runs")
        text += "<br/><small>" + mermaid_escape(" · ".join(extras)) + "</small>"
        start, end = MERMAID_SHAPES[box.kind]
        style = highlights.get(box.id, box.kind)
        return f"    n{box.id}{start}{text}{end}:::{style}"

    for scope, members in by_scope.items():
        if scope is None:
            lines += [node_line(box) for box in members]
        else:
            lines.append(f'  subgraph f_{scope} ["{mermaid_escape(scope)}()"]')
            lines += [node_line(box) for box in members]
            lines.append("  end")
    for box in items:
        for parent in box.parents:
            arrow = "==>" if parent in highlights and box.id in highlights else "-->"
            lines.append(f"    n{parent} {arrow} n{box.id}")
    used = {highlights.get(box.id, box.kind) for box in items}
    lines += [
        f"  classDef {name} {style}"
        for name, style in MERMAID_CLASSES.items()
        if name in used
    ]
    return "\n".join(lines)


def render_markdown(graph: FlowGraph) -> str:
    stats = graph.stats()
    receipt = [f"- {line}" for line in receipt_lines(graph)]
    return "\n".join(
        [
            f"#### `{graph.path}`",
            "",
            f"**{headline(stats)}**",
            "",
            *receipt,
            *([""] if receipt else []),
            "```mermaid",
            render_mermaid(graph, title=False),
            "```",
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    from torchlight.cli import git_revision

    parser = argparse.ArgumentParser(
        prog="torchlight map",
        description=(
            "Draw what PySpark code asks Spark to do: reads, joins, shuffles, "
            "runs and writes. Reads the code only; nothing is executed."
        ),
        epilog="Exit codes: 0 = mapped, 2 = errors (other files are still mapped).",
    )
    parser.add_argument(
        "paths",
        nargs="+",
        type=Path,
        help="Files or directories to map (.py, .ipynb, or directories).",
    )
    parser.add_argument(
        "--format",
        choices=("text", "mermaid", "markdown", "json"),
        default="text",
        help="text (terminal, default), mermaid, markdown (Mermaid with a "
        "headline, for pull request comments and job summaries), or json "
        "(a short summary for coding agents).",
    )
    parser.add_argument(
        "--blast-radius",
        metavar="REF",
        help="Summarize Spark flow changed since REF and HEAD's merge base (text or markdown).",
    )
    parser.add_argument(
        "--changed-from",
        type=git_revision,
        metavar="REF",
        help="Show flow changes since the merge base of REF and HEAD.",
    )
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="Color text output (default: auto, when writing to a terminal "
        "and NO_COLOR is unset).",
    )
    parser.add_argument(
        "--ascii",
        action="store_true",
        help="Draw text output with ASCII characters only.",
    )
    parser.add_argument(
        "--assume-spark-session",
        action="append",
        metavar="NAME",
        help="Explicitly treat an existing name as a SparkSession; repeatable.",
    )
    config_group = parser.add_mutually_exclusive_group()
    config_group.add_argument(
        "--config",
        type=Path,
        metavar="PATH",
        help="Read [tool.torchlight] from this TOML file instead of discovering one.",
    )
    config_group.add_argument(
        "--no-config",
        action="store_true",
        help="Ignore project configuration.",
    )
    return parser


def use_color(choice: str) -> bool:
    if choice != "auto":
        return choice == "always"
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ


def can_encode(text: str) -> bool:
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return False
    return True


def main(argv: list[str]) -> int:
    from torchlight.config import valid_session_name

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.blast_radius is not None and args.changed_from is not None:
        parser.error("use either --blast-radius or --changed-from, not both")
    if args.blast_radius is not None and args.format not in {"text", "markdown"}:
        parser.error("--blast-radius supports --format text or markdown")
    if args.changed_from is not None and args.format == "json":
        parser.error("--changed-from supports --format text, mermaid or markdown")
    try:
        config = load_config(config_path=args.config, no_config=args.no_config)
    except ConfigError as exc:
        print(f"torchlight: configuration error: {exc}", file=sys.stderr)
        return 2
    sessions = config.assume_sessions
    if args.assume_spark_session:
        bad = [n for n in args.assume_spark_session if not valid_session_name(n)]
        if bad:
            print(
                f"torchlight: expected a Python variable name, not {bad[0]!r}",
                file=sys.stderr,
            )
            return 2
        sessions = tuple(args.assume_spark_session)
    config = replace(config, assume_sessions=sessions)
    if args.changed_from is not None:
        from torchlight.mapdiff import main as diff_main

        return diff_main(args, config)

    if args.blast_radius is not None:
        from torchlight.blast import run

        return run(
            args.paths,
            args.blast_radius,
            config,
            markdown=args.format == "markdown",
            ascii_only=args.ascii or not can_encode("".join(UNICODE.values())),
        )

    errors: list[str] = []
    outputs: list[str] = []
    empty: list[Path] = []
    explicit: set[Path] = set()
    files: list[Path] = []
    for path in args.paths:
        if path.is_dir():
            files.extend(
                iter_source_files(
                    path,
                    is_excluded=config.is_excluded,
                    on_error=lambda exc: errors.append(
                        f"{exc.filename}: {exc.strerror or exc}"
                    ),
                )
            )
        elif path.is_file() and path.suffix in SOURCE_SUFFIXES:
            files.append(path)
            explicit.add(path)
        else:
            reason = (
                "unsupported file type (expected .py or .ipynb)"
                if path.exists()
                else "no such file or directory"
            )
            errors.append(f"{path}: {reason}")

    ascii_only = args.ascii or not can_encode("".join(UNICODE.values()))
    color = use_color(args.color)
    seen: set[Path] = set()
    graphs: list[FlowGraph] = []
    for file in files:
        if file.resolve() in seen:
            continue
        seen.add(file.resolve())
        graph, file_errors = record_file(file, config.assume_sessions)
        errors.extend(file_errors)
        if not graph.nodes:
            if file in explicit and not file_errors:
                empty.append(file)
            continue
        if args.format == "json":
            graphs.append(graph)
        elif args.format == "mermaid":
            outputs.append(render_mermaid(graph))
        elif args.format == "markdown":
            outputs.append(render_markdown(graph))
        else:
            outputs.append(render_text(graph, color=color, ascii_only=ascii_only))

    if args.format == "json":
        from torchlight.mapjson import render_json

        print(render_json(graphs, empty, errors))
        for error in errors:
            print(f"torchlight: {error}", file=sys.stderr)
        return 2 if errors else 0

    # Mermaid has one diagram per document: use markdown for several files.
    text = "\n\n".join(outputs)
    for file in empty:
        note = f"{file}: no Spark DataFrame flow found"
        text += ("\n\n" if text else "") + (
            {"text": note, "mermaid": f"%% {note}"}.get(args.format, f"<!-- {note} -->")
        )
    if not outputs and not empty and not errors:
        text = "No Spark DataFrame flow found."
    if text:
        print(text)
    for error in errors:
        print(f"torchlight: {error}", file=sys.stderr)
    return 2 if errors else 0
