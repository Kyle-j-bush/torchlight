# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""Summarize what a Git change touches in the current Spark flow."""

import sys
from html import escape
from pathlib import Path

from torchlight.config import Config
from torchlight.files import IGNORED_DIRS, SOURCE_SUFFIXES
from torchlight.flow import FlowGraph, record_file
from torchlight.git import GitComparison, GitError
from torchlight.maps import (
    ASCII,
    ASCII_TEXT,
    UNICODE,
    location_text,
    plural,
    render_mermaid,
)


def summarize(
    graph: FlowGraph,
    ranges: tuple[tuple[int, int], ...] | None,
    *,
    markdown: bool,
    ascii_only: bool,
) -> str:
    touched = {
        node.id
        for node in graph.nodes.values()
        if ranges is None
        or any(
            start <= node.end_line and node.location.line <= end
            for start, end in ranges
        )
    }
    if not touched:
        return ""

    # The recorder adds parents before their children, including at joins.
    affected = set(touched)
    for node in graph.nodes.values():
        if affected.intersection(node.parents):
            affected.add(node.id)

    outputs = []
    runs = 0
    glyphs = ASCII if ascii_only and not markdown else UNICODE
    for node in graph.nodes.values():
        if node.id not in affected:
            continue
        runs += node.runs
        if node.output:
            label = node.label
            if markdown:
                label = f"<code>{escape(label)}</code>"
            elif ascii_only:
                label = label.translate(ASCII_TEXT)
            where = location_text(node, glyphs)
            outputs.append(f"- {label} ({where})")

    path = graph.path.replace("\n", r"\n").replace("\r", r"\r")
    if markdown:
        path = f"<code>{escape(path)}</code>"
    lines = [
        f"This change touches {plural(len(touched), 'step')} in {path} and affects "
        f"{plural(len(outputs), 'output')} and {plural(runs, 'run')}."
    ]
    if outputs:
        lines += ["", *outputs]
    if markdown:
        highlights = dict.fromkeys(affected, "downstream") | dict.fromkeys(
            touched, "touched"
        )
        lines += [
            "",
            "Touched steps have solid orange borders; downstream steps have dashed blue borders.",
            "",
            "```mermaid",
            render_mermaid(graph, title=False, highlights=highlights),
            "```",
        ]
    return "\n".join(lines)


def run(
    paths: list[Path],
    ref: str,
    config: Config,
    *,
    markdown: bool,
    ascii_only: bool,
) -> int:
    try:
        comparison = GitComparison.from_ref(config.root, ref)
    except ValueError as exc:
        print(f"torchlight: Git comparison error: {exc}", file=sys.stderr)
        return 2

    errors = []
    names = set()
    changed_sources = {
        Path(name)
        for name in comparison.changes
        if Path(name).suffix in SOURCE_SUFFIXES
    }
    for path in paths:
        try:
            name = comparison.name(path)
            if path.is_dir():
                directory = Path(name)
                names.update(
                    source
                    for source in changed_sources
                    if source.is_relative_to(directory)
                    and not IGNORED_DIRS.intersection(
                        source.relative_to(directory).parts[:-1]
                    )
                )
            elif path.is_file() and path.suffix in SOURCE_SUFFIXES:
                if Path(name) in changed_sources:
                    names.add(Path(name))
            elif path.exists():
                errors.append(f"{path}: unsupported file type (expected .py or .ipynb)")
            elif name not in comparison.deleted:
                errors.append(f"{path}: no such file or directory")
        except (GitError, OSError) as exc:
            errors.append(f"{path}: {exc}")

    summaries = []
    for relative in sorted(names):
        file = comparison.root / relative
        if config.is_excluded(file):
            continue
        try:
            comparison.name(file)
            if not file.is_file():
                raise GitError("not a regular file")
            # shortcut: notebook JSON lines are not code lines; use code-cell
            # diffs if notebook-level attribution becomes too broad.
            ranges = (
                None
                if file.suffix == ".ipynb"
                else comparison.changed_lines(relative.as_posix())
            )
            if ranges == ():
                continue
            graph, file_errors = record_file(file, config.assume_sessions)
            errors.extend(file_errors)
            graph.path = relative.as_posix()
            summary = summarize(graph, ranges, markdown=markdown, ascii_only=ascii_only)
            if summary:
                summaries.append(summary)
        except (GitError, OSError) as exc:
            errors.append(f"{file}: {exc}")

    if summaries:
        print("\n\n".join(summaries))
    elif not errors:
        print("No changed Spark flow found.")
    for error in errors:
        print(f"torchlight: {error}", file=sys.stderr)
    return 2 if errors else 0
