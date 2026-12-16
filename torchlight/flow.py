# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""Record a file's Spark DataFrame flow (reads, steps, shuffles, runs, writes).

The recorder reuses SparkAnalyzer's conservative value tracking, so the flow it
records only follows values the linter can prove are Spark objects. Where the
analyzer loses track, the flow shows an unknown `?` step instead of guessing.
Nothing is imported or executed.
"""

import ast
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from torchlight.analysis import READ_METHODS, WRITE_METHODS, SparkAnalyzer, sql_text
from torchlight.diagnostics import Location
from torchlight.facts import Value

# Steps where Spark may move rows between machines. Optimizers can avoid some
# (for example, broadcast joins), so counts are "up to".
WIDE_METHODS = {
    "agg",
    "distinct",
    "dropDuplicates",
    "drop_duplicates",
    "groupBy",
    "groupby",
    "cube",
    "join",
    "orderBy",
    "repartition",
    "repartitionByRange",
    "rollup",
    "sort",
    "subtract",
}
# Calls that make Spark run. Values are display text.
ACTIONS = {
    "collect": "collect() → driver",
    "count": "count()",
    "first": "first()",
    "foreach": "foreach()",
    "foreachPartition": "foreachPartition()",
    "head": "head()",
    "isEmpty": "isEmpty()",
    "show": "show()",
    "tail": "tail()",
    "take": "take()",
    "toLocalIterator": "toLocalIterator() → driver",
    "toPandas": "toPandas() → driver",
}
# Actions that bring the whole result back to Python count as outputs.
DRIVER_OUTPUTS = {"collect", "toLocalIterator", "toPandas"}
TEMP_VIEWS = {
    "createGlobalTempView",
    "createOrReplaceGlobalTempView",
    "createOrReplaceTempView",
    "createTempView",
}
SECOND_INPUT = {
    "join",
    "subtract",
    "union",
    "unionAll",
    "unionByName",
}
# Calls that take a DataFrame without consuming its data.
HARMLESS_CALLS = {
    "bool",
    "broadcast",
    "callable",
    "debug",
    "error",
    "exception",
    "getattr",
    "hasattr",
    "hash",
    "id",
    "info",
    "isinstance",
    "len",
    "print",
    "repr",
    "setattr",
    "str",
    "type",
    "warning",
}
LABEL_LIMIT = 44


@dataclass
class FlowNode:
    """One recorded step. Kinds: input, source, step, shuffle, run, output,
    unknown, and merge (a value that depends on which branch ran)."""

    id: int
    kind: str
    label: str
    location: Location
    end_line: int
    parents: list[int] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    scope: str | None = None
    in_loop: bool = False
    runs: bool = False
    output: bool = False
    cache_seq: int | None = None
    warning: str | None = None


@dataclass
class FlowStats:
    inputs: int
    outputs: int
    shuffles: int
    runs: int
    loop_runs: int
    unknown: int
    reads: dict[int, int]
    recomputed: dict[int, int]

    @property
    def max_reads(self) -> int:
        return max(self.reads.values(), default=0)


@dataclass
class FlowGraph:
    path: str
    nodes: dict[int, FlowNode] = field(default_factory=dict)

    def children(self) -> dict[int, list[int]]:
        result: dict[int, list[int]] = {node: [] for node in self.nodes}
        for node in self.nodes.values():
            for parent in dict.fromkeys(node.parents):
                result[parent].append(node.id)
        return result

    def stats(self) -> FlowStats:
        """Count what the code asks Spark to do, simulating caching in order.

        Each run recomputes everything above it, except a DataFrame cached
        before that run and already computed by an earlier run.
        """
        nodes = self.nodes
        reads: Counter[int] = Counter()
        recomputed: Counter[int] = Counter()
        computed: set[int] = set()
        runs = sorted(n.id for n in nodes.values() if n.runs)
        for run in runs:
            seen, stack = set(), [run]
            while stack:
                current = stack.pop()
                if current in seen:
                    continue
                seen.add(current)
                node = nodes[current]
                cached = node.cache_seq is not None and node.cache_seq < run
                if cached and current != run:
                    if current in computed:
                        continue
                    computed.add(current)
                recomputed[current] += 1
                if node.kind == "input":
                    reads[current] += 1
                stack.extend(node.parents)
        return FlowStats(
            inputs=sum(n.kind == "input" for n in nodes.values()),
            outputs=sum(n.output for n in nodes.values()),
            shuffles=sum(n.kind == "shuffle" for n in nodes.values()),
            runs=len(runs),
            loop_runs=sum(nodes[r].in_loop for r in runs),
            unknown=sum(n.kind == "unknown" for n in nodes.values()),
            reads=dict(reads),
            recomputed=dict(recomputed),
        )


def literal_text(expr: ast.expr | None) -> str | None:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    return None


def shorten(text: str, limit: int = LABEL_LIMIT) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


FUNCTION_MODULES = re.compile(r"\b(?:F|f|sf|fn|functions|psf)\.")
COLUMN_CALLS = re.compile(r"\bcol(?:umn)?\((['\"])([^'\"]*)\1\)")
QUOTED = re.compile(r"(['\"])([^'\"]*)\1")


def describe(expr: ast.expr | None, limit: int = LABEL_LIMIT) -> str:
    """Compact source text: `F.col("a") == "b"` becomes `a == b`."""
    if expr is None:
        return ""
    if (text := literal_text(expr)) is not None:
        return shorten(text, limit)
    if isinstance(expr, (ast.List, ast.Tuple)):
        return shorten(", ".join(describe(e, limit) for e in expr.elts), limit)
    if isinstance(expr, ast.JoinedStr):
        text = "".join(
            part.value if isinstance(part, ast.Constant) else "{…}"
            for part in expr.values
        )
        return shorten(text, limit)
    text = ast.unparse(expr)
    text = FUNCTION_MODULES.sub("", text)
    text = COLUMN_CALLS.sub(r"\2", text)
    text = QUOTED.sub(r"\2", text)
    return shorten(text, limit)


def describe_arguments(call: ast.Call, limit: int = LABEL_LIMIT) -> str:
    parts = [describe(argument, limit) for argument in call.args]
    parts.extend(
        f"{kw.arg}={describe(kw.value, limit)}" for kw in call.keywords if kw.arg
    )
    return shorten(", ".join(p for p in parts if p), limit)


def chain_calls(expr: ast.expr) -> dict[str, ast.Call]:
    """Calls earlier in a fluent chain, nearest first: `.format("delta")` etc."""
    calls: dict[str, ast.Call] = {}
    while True:
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute):
            calls.setdefault(expr.func.attr, expr)
            expr = expr.func.value
        elif isinstance(expr, ast.Attribute):
            expr = expr.value
        else:
            return calls


def keyword(call: ast.Call, name: str, position: int | None = None):
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    if position is not None and len(call.args) > position:
        return call.args[position]
    return None


def callee_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        inner = func.value
        if isinstance(inner, ast.Name):
            return f"{inner.id}.{func.attr}"
        return func.attr
    return "call"


def unwrap_broadcast(expr: ast.expr | None) -> ast.expr | None:
    """`F.broadcast(df)` is a join hint around a DataFrame, not a new one."""
    if (
        isinstance(expr, ast.Call)
        and callee_name(expr).split(".")[-1] == "broadcast"
        and len(expr.args) == 1
        and not expr.keywords
    ):
        return expr.args[0]
    return expr


SQL_TABLES = re.compile(r"\b(?:FROM|JOIN)\s+([`\w.{}]+)", re.IGNORECASE)


class FlowRecorder(SparkAnalyzer):
    """SparkAnalyzer that also records each proven DataFrame step as a graph."""

    def __init__(self, path: str, assume_sessions: tuple[str, ...] = ()):
        super().__init__(path, assume_sessions)
        self.graph = FlowGraph(path)
        self.results: dict[ast.AST, Value | None] = {}
        self.unknown_calls: dict[ast.AST, int] = {}
        # Names bound to the result of a `?` call, so later joins can link to it.
        self.unknown_names: dict[str, int] = {}
        self.merges: dict[frozenset[int], int] = {}
        self.sequence = 0

    # Recording -----------------------------------------------------------

    def _context(self, node: ast.AST) -> tuple[str | None, bool]:
        scope, in_loop, current = None, False, node
        while (current := self.parents.get(current)) is not None:
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope = scope or current.name
                break
            if isinstance(current, ast.Lambda):
                break
            if isinstance(
                current,
                (ast.For, ast.AsyncFor, ast.While, ast.comprehension),
            ):
                in_loop = True
        return scope, in_loop

    def _new(self, kind: str, label: str, node: ast.AST, parents=(), **details) -> int:
        self.sequence += 1
        scope, in_loop = self._context(node)
        self.graph.nodes[self.sequence] = FlowNode(
            id=self.sequence,
            kind=kind,
            label=label,
            location=self._location(node),
            end_line=getattr(node, "end_lineno", None) or node.lineno,
            parents=[p for p in parents if p is not None],
            scope=scope,
            in_loop=in_loop,
            **details,
        )
        return self.sequence

    def _flow(self, value: Value | None, expr: ast.expr | None) -> int | None:
        """The node that produced value, creating a `?` source if it has none."""
        if value is None or value.kind not in {
            "frame",
            "grouped",
            "writer",
            "writer_v2",
            "frame_na",
        }:
            return None
        if value.flow_node is not None:
            return value.flow_node
        if expr is None:
            return None
        name = expr.id if isinstance(expr, ast.Name) else describe(expr, 24)
        if value.origin.startswith("Annotated as"):
            node = self._new("source", f"{name} (passed in)", expr)
        else:
            node = self._new("unknown", f"? {name} (from earlier code)", expr)
        if isinstance(expr, ast.Name) and self.state.get(expr.id) is value:
            self.state[expr.id] = replace(value, flow_node=node)
        return node

    def _other(self, call: ast.Call) -> int | None:
        """The second input of a join or union: tracked, or a `?` box."""
        other = unwrap_broadcast(keyword(call, "other", 0))
        if other is None:
            return None
        node = self._flow(self.results.get(other), other)
        if node is not None:
            return node
        if other in self.unknown_calls:
            return self.unknown_calls[other]
        if isinstance(other, ast.Name) and other.id in self.unknown_names:
            return self.unknown_names[other.id]
        return self._new("unknown", f"? {describe(other, 28)}", other)

    def _step_label(self, name: str, call: ast.Call) -> str:
        first = call.args[0] if call.args else None
        if name == "join":
            on = keyword(call, "on", 1)
            how = literal_text(keyword(call, "how", 2))
            hinted = keyword(call, "other", 0)
            other = unwrap_broadcast(hinted)
            label = f"join {other.id}" if isinstance(other, ast.Name) else "join"
            if other is not hinted:
                label += " (broadcast)"
            if on is not None:
                label += f" on {describe(on, 24)}"
            if how and how != "inner":
                label += f" ({how})"
            return label
        if name in {"union", "unionAll", "unionByName", "subtract"}:
            other = keyword(call, "other", 0)
            return f"{name} {other.id}" if isinstance(other, ast.Name) else name
        if name in {"filter", "where"}:
            return f"filter {describe(first, 32)}"
        if name in {"withColumn", "withColumnRenamed"} and first is not None:
            return f"{name} {describe(first, 28)}"
        arguments = describe_arguments(call, 32)
        return f"{name} {arguments}" if arguments else name

    def _input_label(self, value: Value, name: str, call: ast.Call) -> str:
        if value.kind == "reader":
            chain = chain_calls(call.func.value)
            fmt = name
            if name == "load" and "format" in chain:
                fmt = (
                    describe(chain["format"].args[0], 12)
                    if chain["format"].args
                    else "load"
                )
            path = keyword(call, "path", 0) or keyword(call, "tableName", 0)
            return shorten(f"{fmt} {describe(path, 40)}".strip())
        if name == "table":
            return shorten(f"table {describe(keyword(call, 'tableName', 0), 40)}")
        if name == "sql":
            text = sql_text(call) or ""
            tables = list(dict.fromkeys(SQL_TABLES.findall(text)))
            if tables:
                return shorten("sql from " + ", ".join(t.strip("`") for t in tables))
            return "sql query"
        if name == "createDataFrame":
            return "createDataFrame (rows in code)"
        return shorten(f"{name}({describe_arguments(call, 30)})")

    def _output_label(self, value: Value, name: str, call: ast.Call) -> str:
        chain = chain_calls(call.func.value)
        target = keyword(call, "path", 0)
        if value.kind == "writer_v2":
            write_to = chain.get("writeTo")
            table = describe(write_to.args[0], 36) if write_to and write_to.args else ""
            return shorten(f"table {table} ({name})")
        mode = keyword(call, "mode")
        if mode is None and "mode" in chain and chain["mode"].args:
            mode = chain["mode"].args[0]
        if name == "saveAsTable":
            label = f"table {describe(keyword(call, 'name', 0), 36)}"
        elif name == "insertInto":
            label = f"insert into {describe(keyword(call, 'tableName', 0), 32)}"
        else:
            fmt = name
            if name == "save" and "format" in chain and chain["format"].args:
                fmt = describe(chain["format"].args[0], 12)
            label = f"{fmt} {describe(target, 36)}".strip()
        if mode is not None:
            label += f" ({describe(mode, 12)})"
        return shorten(label, LABEL_LIMIT + 12)

    def _method(self, value: Value, name: str, node: ast.Call) -> Value | None:
        result = super()._method(value, name, node)
        receiver = node.func.value
        kind = value.kind

        def produced(step: int) -> Value | None:
            return replace(result, flow_node=step) if result is not None else None

        if kind == "session" and result is not None and result.kind == "frame":
            if name in {"createDataFrame", "range", "sql", "table"}:
                label = self._input_label(value, name, node)
                return produced(self._new("input", label, node))
        if kind == "reader" and name in READ_METHODS and result is not None:
            return produced(
                self._new("input", self._input_label(value, name, node), node)
            )
        if (kind == "writer" and name in WRITE_METHODS) or (
            kind == "writer_v2"
            and name
            in {
                "append",
                "create",
                "createOrReplace",
                "overwrite",
                "overwritePartitions",
                "replace",
            }
        ):
            self._new(
                "output",
                self._output_label(value, name, node),
                node,
                [self._flow(value, receiver)],
                runs=True,
                output=True,
            )
            return result
        if kind == "grouped" and result is not None and result.kind == "frame":
            parent = self._flow(value, receiver)
            group = self.graph.nodes.get(parent) if parent else None
            children = [n for n in self.graph.nodes.values() if parent in n.parents]
            if group is not None and group.kind == "shuffle" and not children:
                if group.label.startswith(("groupBy", "groupby", "rollup", "cube")):
                    group.label = shorten(f"{group.label} → {name}")
                    group.end_line = node.end_lineno or node.lineno
                    return replace(result, flow_node=parent)
            return produced(self._new("shuffle", f"{name}", node, [parent]))
        if kind == "frame_na" and result is not None:
            parent = self._flow(value, receiver)
            return produced(self._new("step", f"na.{name}", node, [parent]))
        if kind != "frame":
            return result

        parent = self._flow(value, receiver)
        if name in {"cache", "persist", "checkpoint", "localCheckpoint"}:
            if parent is not None and self.graph.nodes[parent].cache_seq is None:
                self.graph.nodes[parent].cache_seq = self.sequence
            return result
        if name in {"alias", "unpersist"}:
            return result
        if name in ACTIONS:
            self._new(
                "run",
                ACTIONS[name],
                node,
                [parent],
                runs=True,
                output=name in DRIVER_OUTPUTS,
            )
            return result
        if name in TEMP_VIEWS:
            view = describe(keyword(node, "name", 0), 32)
            self._new("output", f"temp view {view}", node, [parent], output=True)
            return result
        if result is None:
            return None
        if name == "writeTo":
            return result
        parents = [parent]
        if name in SECOND_INPUT:
            parents.append(self._other(node))
        kind_of_step = "shuffle" if name in WIDE_METHODS else "step"
        if name == "repartition" and not node.args and not node.keywords:
            kind_of_step = "step"
        warning = None
        if name in {"coalesce", "repartition"} and (
            result.single_partition is not None
            and result.single_partition == self._location(node)
        ):
            warning = "one partition"
        step = self._new(
            kind_of_step,
            shorten(self._step_label(name, node)),
            node,
            parents,
            warning=warning,
        )
        return replace(result, flow_node=step)

    def _expr(self, node):
        value = super()._expr(node)
        if not isinstance(node, ast.Call):
            if node is not None:
                self.results[node] = value
            return value
        if (
            value is not None
            and value.kind == "frame"
            and value.flow_node is None
            and isinstance(node.func, ast.Name)
        ):
            # A plain function annotated `-> DataFrame`; its body is not followed.
            value = replace(
                value,
                flow_node=self._new("source", f"{node.func.id}() result", node),
            )
        elif value is None:
            self._opaque_call(node)
        self.results[node] = value
        return value

    def _opaque_call(self, node: ast.Call) -> None:
        """A tracked DataFrame passed to code Torchlight does not follow."""
        if isinstance(node.func, ast.Attribute):
            if self.results.get(node.func.value) is not None:
                return  # A Spark method: _method recorded it if it matters.
            name = node.func.attr
        elif isinstance(node.func, ast.Name):
            name = node.func.id
        else:
            return
        if name in HARMLESS_CALLS:
            return
        parents = []
        for argument in [*node.args, *(kw.value for kw in node.keywords)]:
            if isinstance(argument, ast.Starred):
                argument = argument.value
            value = self.results.get(argument)
            if value is not None and value.kind == "frame":
                parents.append(self._flow(value, argument))
        if not any(parents):
            return
        if name == "display":
            self.unknown_calls[node] = self._new(
                "run", "display()", node, parents, runs=True
            )
            return
        self.unknown_calls[node] = self._new(
            "unknown", f"? {callee_name(node)}()", node, parents
        )

    def _merge_value(self, left, right):
        merged = SparkAnalyzer._merge_value(left, right)
        if merged is None:
            return None
        a, b = left.flow_node, right.flow_node
        if a == b:
            return merged
        if a is None or b is None:
            return replace(merged, flow_node=None)
        if self._descends(b, a):
            return replace(merged, flow_node=b)
        if self._descends(a, b):
            return replace(merged, flow_node=a)
        key = frozenset((a, b))
        if key not in self.merges:
            later = max((self.graph.nodes[a], self.graph.nodes[b]), key=lambda n: n.id)
            self.sequence += 1
            self.graph.nodes[self.sequence] = FlowNode(
                id=self.sequence,
                kind="merge",
                label="either branch",
                location=later.location,
                end_line=later.end_line,
                parents=[a, b],
                scope=later.scope,
                in_loop=later.in_loop,
            )
            self.merges[key] = self.sequence
        return replace(merged, flow_node=self.merges[key])

    def _merge(self, *states):
        result = super()._merge(*states)
        for name, value in result.items():
            node = self.graph.nodes.get(value.flow_node)
            if node is not None and node.kind == "merge" and name not in node.names:
                node.names.append(name)
        return result

    def _descends(self, node: int, ancestor: int) -> bool:
        stack, seen = [node], set()
        while stack:
            current = stack.pop()
            if current == ancestor:
                return True
            if current not in seen:
                seen.add(current)
                stack.extend(self.graph.nodes[current].parents)
        return False

    def _remember_names(self, targets) -> None:
        for target in targets:
            if isinstance(target, ast.Name):
                value = self.state.get(target.id)
                if value is not None and value.flow_node is not None:
                    names = self.graph.nodes[value.flow_node].names
                    if target.id not in names:
                        names.append(target.id)

    def _bind(self, target, value=None):
        if isinstance(target, ast.Name):
            self.unknown_names.pop(target.id, None)
        super()._bind(target, value)

    def visit_Assign(self, node):
        super().visit_Assign(node)
        self._remember_names(node.targets)
        if node.value in self.unknown_calls:
            unknown = self.unknown_calls[node.value]
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.unknown_names[target.id] = unknown
                    self.graph.nodes[unknown].names.append(target.id)

    def visit_AnnAssign(self, node):
        super().visit_AnnAssign(node)
        self._remember_names([node.target])


def record_file(
    path: Path, assume_sessions: tuple[str, ...] = ()
) -> tuple[FlowGraph, list[str]]:
    """Record one .py or .ipynb file's flow. Returns (graph, errors)."""
    from torchlight.files import scan_python_source
    from torchlight.notebooks import scan_notebook_source

    recorder = FlowRecorder(str(path), assume_sessions)
    try:
        source = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        return recorder.graph, [f"{path}: {exc}"]
    scan = scan_notebook_source if path.suffix == ".ipynb" else scan_python_source
    _, errors = scan(path, source, assume_sessions=assume_sessions, analyzer=recorder)
    return recorder.graph, errors


def record_source(
    source: str, path: str = "<source>", assume_sessions: tuple[str, ...] = ()
) -> tuple[FlowGraph, list[str]]:
    """Record Python source held in memory."""
    from torchlight.files import scan_python_source

    recorder = FlowRecorder(path, assume_sessions)
    _, errors = scan_python_source(
        Path(path), source, assume_sessions=assume_sessions, analyzer=recorder
    )
    return recorder.graph, errors
