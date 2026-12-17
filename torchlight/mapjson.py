# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""`torchlight map --format json`: a short, stable summary for coding agents."""

import json

from torchlight.flow import FlowGraph
from torchlight.maps import ASCII, boxes, headline, recompute_notes

SCHEMA_VERSION = 1
COUNTS = ("inputs", "outputs", "shuffles", "runs", "loop_runs", "unknown", "max_reads")


def summarize(graph: FlowGraph | None, path: str) -> dict:
    """One file's summary. `graph=None` means no Spark flow was found."""
    result: dict = {"path": path}
    nodes = list(graph.nodes.values()) if graph else []
    stats = graph.stats() if graph else None

    def where(node, **extra) -> dict:
        return {"label": node.label, "line": node.location.line, **extra}

    def pick(keep, make):
        return sorted(
            (make(n) for n in nodes if keep(n)),
            key=lambda item: (item["line"], item["label"]),
        )

    if stats:
        result["headline"] = headline(stats, ASCII)
        result["counts"] = {name: getattr(stats, name) for name in COUNTS}
    else:
        result["headline"] = "no Spark DataFrame flow found"
        result["counts"] = dict.fromkeys(COUNTS, 0)
    result["inputs"] = pick(
        lambda n: n.kind == "input",
        lambda n: where(
            n,
            name=n.names[0] if n.names else None,
            cell=n.location.cell,
            reads=stats.reads.get(n.id, 0),
        ),
    )
    result["shuffles"] = pick(lambda n: n.kind == "shuffle", where)
    result["runs"] = pick(lambda n: n.runs, lambda n: where(n, in_loop=n.in_loop))
    result["outputs"] = pick(lambda n: n.output, where)
    result["unknowns"] = pick(lambda n: n.kind == "unknown", where)
    items = boxes(graph) if graph else []
    result["recomputed"] = sorted(
        (
            {"name": box.name or None, "line": box.location.line, "runs": count}
            for box in items
            if (count := recompute_notes(items).get(box.id))
        ),
        key=lambda item: (item["line"], item["name"] or ""),
    )
    return result


def render_json(graphs: list[FlowGraph], empty: list, errors: list[str]) -> str:
    files = [summarize(graph, graph.path) for graph in graphs]
    files += [summarize(None, str(path)) for path in empty]
    document = {
        "schema_version": SCHEMA_VERSION,
        "files": sorted(files, key=lambda item: item["path"]),
        "errors": sorted(errors),
    }
    return json.dumps(document, indent=2)
