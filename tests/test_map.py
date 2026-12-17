# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from torchlight.cli import main
from torchlight.facts import Value
from torchlight.flow import record_file, record_source
from torchlight.maps import headline, render_markdown, render_mermaid, render_text

PRELUDE = (
    "from pyspark.sql import SparkSession, DataFrame\n"
    "from pyspark.sql import functions as F\n"
    "spark = SparkSession.builder.getOrCreate()\n"
)
ETL = PRELUDE + (
    'orders = spark.read.parquet("s3://lake/orders")\n'
    'customers = spark.table("crm.customers")\n'
    'enriched = orders.join(customers, "customer_id")\n'
    'enriched = enriched.filter(F.col("status") == "paid")\n'
    "print(enriched.count())\n"
    'daily = enriched.groupBy("order_date").agg(F.sum("amount").alias("revenue"))\n'
    'daily.coalesce(1).write.mode("overwrite").csv("s3://reports/daily")\n'
    'top = enriched.orderBy(F.desc("amount")).limit(100)\n'
    'top.toPandas().to_csv("top.csv")\n'
)
ETL_MAP = """\
etl.py  2 inputs → 2 outputs · 3 shuffles · 3 runs · inputs read up to 3×
  Receipt: reads orders 3×, customers 3× · shuffles 5× (3 in the code) · 3 runs
  Tip: cache `enriched` after L7 (before count() at L8) — saves up to 4 reads (orders 2×, customers 2×) and 2 repeated shuffles.

  ●    orders = parquet s3://lake/orders · read 3×   L4
  │ ●  customers = table crm.customers · read 3×     L5
  ├─┘
  ⇄    enriched = join customers on customer_id      L6
  ○    enriched = filter status == paid              L7
  │    ↻ recomputed by each of 3 runs (not cached)
  ├─┐
  │ ▶  count()                                       L8
  ├─┐
  │ ⇄  daily = groupBy order_date → agg              L9
  │ ○  coalesce 1 · ⚠ one partition                  L10
  │ ■  csv s3://reports/daily (overwrite)            L10
  ⇄    orderBy desc(amount)                          L11
  ○    top = limit 100                               L11
  ▶    toPandas() → driver                           L12

  ● read   ○ step   ⇄ shuffle (rows move between machines)   ▶ Spark runs   ■ write
  Each ▶ redoes the steps above it that are not cached, so orders is read up to 3 times."""


def graph_of(source: str, path: str = "job.py"):
    graph, errors = record_source(source, path)
    if errors:
        raise AssertionError(errors)
    return graph


def kinds(graph) -> list[tuple[str, str]]:
    return [(node.kind, node.label) for node in graph.nodes.values()]


class FlowRecordingTests(unittest.TestCase):
    def test_example_job_counts(self):
        stats = graph_of(ETL).stats()
        self.assertEqual(
            (stats.inputs, stats.outputs, stats.shuffles, stats.runs, stats.max_reads),
            (2, 2, 3, 3, 3),
        )
        self.assertEqual(
            headline(stats),
            "2 inputs → 2 outputs · 3 shuffles · 3 runs · inputs read up to 3×",
        )

    def test_text_map_matches_golden_output(self):
        self.assertEqual(render_text(graph_of(ETL, "etl.py")), ETL_MAP)

    def test_cache_before_runs_reads_inputs_once(self):
        source = ETL.replace(
            "print(enriched.count())", "enriched.cache()\nprint(enriched.count())"
        )
        stats = graph_of(source).stats()
        self.assertEqual(stats.max_reads, 1)
        self.assertIn("each input read once", headline(stats))

    def test_cache_after_first_run_only_helps_later_runs(self):
        source = ETL.replace(
            "print(enriched.count())", "print(enriched.count())\nenriched.cache()"
        )
        self.assertEqual(graph_of(source).stats().max_reads, 2)

    def test_reads_and_writes_are_labeled_from_the_chain(self):
        graph = graph_of(
            PRELUDE
            + 'df = spark.read.format("delta").option("a", 1).load(f"{root}/x")\n'
            + 'df.write.format("delta").mode("append").save("/out")\n'
            + 'df.writeTo("cat.db.t").using("iceberg").createOrReplace()\n'
            + 'df.write.saveAsTable("gold.t", mode="overwrite")\n'
            + 'spark.sql("SELECT * FROM a.b JOIN c ON 1=1").createOrReplaceTempView("v")\n'
        )
        self.assertEqual(
            kinds(graph),
            [
                ("input", "delta {…}/x"),
                ("output", "delta /out (append)"),
                ("output", "table cat.db.t (createOrReplace)"),
                ("output", "table gold.t (overwrite)"),
                ("input", "sql from a.b, c"),
                ("output", "temp view v"),
            ],
        )
        # A temporary view is lazy: it is an output, but nothing runs.
        self.assertEqual(graph_of_runs(graph), 3)

    def test_unfollowed_helpers_become_question_marks(self):
        graph = graph_of(
            PRELUDE
            + "from helpers import build\n"
            + 'df = spark.table("t")\n'
            + "features = build(df)\n"
            + 'joined = df.join(features, "id")\n'
            + "joined.unionByName(load_more()).count()\n"
        )
        labels = kinds(graph)
        self.assertIn(("unknown", "? build()"), labels)
        self.assertIn(("unknown", "? load_more()"), labels)
        build = next(n for n in graph.nodes.values() if n.label == "? build()")
        join = next(n for n in graph.nodes.values() if n.label.startswith("join"))
        self.assertEqual(build.names, ["features"])
        self.assertIn(build.id, join.parents)
        self.assertEqual(graph.stats().unknown, 2)

    def test_harmless_calls_and_unrelated_values_are_not_drawn(self):
        graph = graph_of(
            PRELUDE
            + 'df = spark.table("t")\n'
            + "print(df)\nlen(df.columns)\nisinstance(df, DataFrame)\n"
            + "other = something.load()\nother.join(x).collect()\n"
        )
        self.assertEqual(kinds(graph), [("input", "table t")])

    def test_branches_merge_and_loops_mark_runs(self):
        graph = graph_of(
            PRELUDE
            + 'df = spark.table("t")\n'
            + "if full:\n    df = df.filter('a')\nelse:\n    df = df.where('b')\n"
            + "for day in days:\n    df.write.parquet(day)\n"
        )
        merge = next(n for n in graph.nodes.values() if n.kind == "merge")
        self.assertEqual((len(merge.parents), merge.names), (2, ["df"]))
        stats = graph.stats()
        self.assertEqual((stats.runs, stats.loop_runs), (1, 1))
        self.assertIn("1 run (1 in a loop)", headline(stats))

    def test_conditional_step_on_one_branch_continues_the_line(self):
        graph = graph_of(
            PRELUDE
            + 'df = spark.table("t")\n'
            + "if full:\n    df = df.filter('a')\n"
            + "df.count()\n"
        )
        self.assertNotIn("merge", [n.kind for n in graph.nodes.values()])

    def test_parameters_and_annotated_functions_are_sources(self):
        graph = graph_of(
            PRELUDE
            + "def load() -> DataFrame:\n    return spark.table('t')\n"
            + "def clean(df: DataFrame):\n    return df.dropna()\n"
            + "load().show()\n"
        )
        labels = kinds(graph)
        self.assertIn(("source", "df (passed in)"), labels)
        self.assertIn(("source", "load() result"), labels)
        clean = next(n for n in graph.nodes.values() if n.label == "dropna")
        self.assertEqual(clean.scope, "clean")

    def test_flow_identity_never_changes_value_equality(self):
        self.assertEqual(Value("frame", "x", flow_node=1), Value("frame", "x"))
        self.assertNotIn("flow_node", repr(Value("frame", "x", flow_node=1)))

    def test_notebook_cells_are_mapped_in_order(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "job.ipynb"
            cells = [
                PRELUDE + "df = spark.table('t')",
                "%matplotlib inline\ndf.count()",
                "df.groupBy('a').count().show()",
            ]
            path.write_text(
                json.dumps(
                    {
                        "cells": [
                            {"cell_type": "code", "source": c, "metadata": {}}
                            for c in cells
                        ]
                    }
                ),
                encoding="utf-8",
            )
            graph, errors = record_file(path)
        self.assertEqual(errors, [])
        self.assertEqual(
            [(n.kind, n.label, n.location.cell) for n in graph.nodes.values()],
            [
                ("input", "table t", 1),
                ("run", "count()", 2),
                ("shuffle", "groupBy a → count", 3),
                ("run", "show()", 3),
            ],
        )


def graph_of_runs(graph) -> int:
    return graph.stats().runs


class RenderTests(unittest.TestCase):
    def test_mermaid_shapes_classes_and_title(self):
        output = render_mermaid(graph_of(ETL, "etl.py"))
        self.assertTrue(output.startswith('---\ntitle: "etl.py · 2 inputs'))
        self.assertIn("flowchart TD", output)
        self.assertIn('n1[("<b>orders</b><br/>parquet s3://lake/orders', output)
        self.assertIn('n3{{"<b>enriched</b><br/>join customers', output)
        self.assertIn('[/"csv s3://reports/daily (overwrite)', output)
        self.assertIn('(["count()', output)
        self.assertIn("n1 --> n3", output)
        self.assertIn("classDef shuffle", output)
        self.assertNotIn("classDef merge", output)

    def test_mermaid_escapes_label_text(self):
        output = render_mermaid(
            graph_of(PRELUDE + "spark.table('t').filter('a < \"b\"').count()\n")
        )
        self.assertIn("filter a #lt; #quot;b#quot;", output)

    def test_markdown_wraps_mermaid_for_pull_requests(self):
        output = render_markdown(graph_of(ETL, "etl.py"))
        self.assertTrue(output.startswith("#### `etl.py`\n\n**2 inputs"))
        self.assertIn("```mermaid\nflowchart TD", output)
        self.assertTrue(output.endswith("```"))

    def test_ascii_output_has_only_ascii(self):
        output = render_text(graph_of(ETL), ascii_only=True)
        self.assertTrue(output.isascii(), output)
        self.assertIn("inputs read up to 3x", output)

    def test_color_wraps_text_in_ansi_codes(self):
        self.assertIn("\033[", render_text(graph_of(ETL), color=True))
        self.assertNotIn("\033[", render_text(graph_of(ETL)))

    def test_separate_functions_are_drawn_apart(self):
        output = render_text(
            graph_of(
                PRELUDE
                + "def a(df: DataFrame):\n    df.count()\n"
                + "spark.table('t').show()\n"
            )
        )
        self.assertIn("in a():", output)
        self.assertIn("\n\n  ●", output)


class MapCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "etl.py"
        self.path.write_text(ETL, encoding="utf-8")

    def run_cli(self, *arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = main(["map", *(str(arg) for arg in arguments)])
        return status, stdout.getvalue(), stderr.getvalue()

    def test_text_map_on_stdout(self):
        status, stdout, stderr = self.run_cli("--no-config", self.path)
        self.assertEqual((status, stderr), (0, ""))
        self.assertIn("2 inputs → 2 outputs", stdout)
        self.assertNotIn("\033[", stdout)

    def test_formats(self):
        status, stdout, _ = self.run_cli(
            "--no-config", "--format", "mermaid", self.path
        )
        self.assertEqual(status, 0)
        self.assertTrue(stdout.startswith("---\ntitle:"))
        status, stdout, _ = self.run_cli(
            "--no-config", "--format", "markdown", self.root
        )
        self.assertEqual(status, 0)
        self.assertIn("```mermaid", stdout)

    def test_file_without_spark_and_missing_file(self):
        plain = self.root / "plain.py"
        plain.write_text("x = 1\n", encoding="utf-8")
        status, stdout, stderr = self.run_cli(
            "--no-config", plain, self.root / "missing.py"
        )
        self.assertEqual(status, 2)
        self.assertIn("plain.py: no Spark DataFrame flow found", stdout)
        self.assertIn("missing.py: no such file or directory", stderr)

    def test_directory_skips_files_without_spark(self):
        (self.root / "plain.py").write_text("x = 1\n", encoding="utf-8")
        status, stdout, _ = self.run_cli("--no-config", self.root)
        self.assertEqual(status, 0)
        self.assertNotIn("plain.py", stdout)

    def test_assumed_session(self):
        path = self.root / "job.py"
        path.write_text("session.table('t').count()\n", encoding="utf-8")
        _, stdout, _ = self.run_cli("--no-config", path)
        self.assertIn("no Spark DataFrame flow found", stdout)
        status, stdout, _ = self.run_cli(
            "--no-config", "--assume-spark-session", "session", path
        )
        self.assertEqual(status, 0)
        self.assertIn("table t", stdout)

    def test_lint_still_scans_paths(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            status = main(["--no-config", str(self.path)])
        self.assertEqual(status, 1)
        self.assertIn("TL002", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
