# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

import unittest
from dataclasses import replace

from tests.test_map import ETL, PRELUDE, graph_of
from torchlight.maps import render_markdown, render_mermaid, render_text
from torchlight.receipt import receipt, receipt_lines


class ReceiptTests(unittest.TestCase):
    def test_docs_example(self):
        self.assertEqual(
            receipt_lines(graph_of(ETL)),
            [
                "Receipt: reads orders 3×, customers 3× · shuffles 5× (3 in the code)"
                " · 3 runs",
                "Tip: cache `enriched` after L7 (before count() at L8) — saves up to"
                " 4 reads (orders 2×, customers 2×) and 2 repeated shuffles.",
            ],
        )

    def test_tip_is_the_node_nearest_the_runs_not_the_raw_input(self):
        tip = receipt(graph_of(ETL)).tip
        self.assertEqual((tip.name, tip.line), ("enriched", 7))

    def test_already_cached_has_no_tip(self):
        source = ETL.replace(
            "print(enriched.count())", "enriched.cache()\nprint(enriched.count())"
        )
        found = receipt(graph_of(source))
        self.assertIsNone(found.tip)
        self.assertEqual(found.reads, [("orders", 1), ("customers", 1)])
        self.assertIn("each input read once", receipt_lines(graph_of(source))[0])

    def test_cache_after_first_run_only_helps_later_runs(self):
        source = ETL.replace(
            "print(enriched.count())", "print(enriched.count())\nenriched.cache()"
        )
        found = receipt(graph_of(source))
        self.assertEqual(found.reads, [("orders", 2), ("customers", 2)])
        # Caching `enriched` is already done; the tip moves upstream and saves less.
        self.assertEqual(found.tip.reads_saved, 2)
        self.assertEqual(found.tip.run, "count()")

    def test_single_run_has_no_tip(self):
        found = receipt(graph_of(PRELUDE + "spark.table('t').filter('a').count()\n"))
        self.assertIsNone(found.tip)
        self.assertEqual(
            receipt_lines(graph_of(PRELUDE + "spark.table('t').count()\n")),
            ["Receipt: each input read once · 1 run"],
        )

    def test_nothing_runs_has_no_receipt(self):
        graph = graph_of(PRELUDE + "spark.table('t').createOrReplaceTempView('v')\n")
        self.assertIsNone(receipt(graph))
        self.assertEqual(receipt_lines(graph), [])

    def test_two_independent_inputs_only_the_shared_one_is_cached(self):
        graph = graph_of(
            PRELUDE
            + "a = spark.table('a')\n"
            + "b = spark.table('b')\n"
            + "a.count()\n"
            + "a.show()\n"
            + "b.count()\n"
        )
        found = receipt(graph)
        self.assertEqual(found.reads, [("a", 2), ("b", 1)])
        self.assertEqual((found.tip.name, found.tip.reads_saved), ("a", 1))
        self.assertEqual(found.tip.saved_by_input, [("a", 1)])

    def test_loop_runs_get_no_tip(self):
        graph = graph_of(
            PRELUDE
            + "df = spark.table('t')\n"
            + "for day in days:\n    df.count()\n    df.show()\n"
        )
        found = receipt(graph)
        self.assertIsNone(found.tip)
        self.assertIn("2 in a loop, counted once", receipt_lines(graph)[0])

    def test_runs_outside_a_loop_still_get_a_tip(self):
        graph = graph_of(
            PRELUDE
            + "df = spark.table('t').filter('a')\n"
            + "df.count()\ndf.show()\n"
            + "for day in days:\n    other = spark.table(day)\n    other.count()\n"
        )
        self.assertEqual(receipt(graph).tip.name, "df")

    def test_unknown_step_is_not_a_candidate_and_does_not_break_the_tip(self):
        graph = graph_of(
            PRELUDE
            + "from helpers import build\n"
            + "df = spark.table('t')\n"
            + "features = build(df)\n"
            + "joined = df.join(features, 'id')\n"
            + "joined.count()\njoined.show()\n"
        )
        self.assertEqual(graph.stats().unknown, 1)
        tip = receipt(graph).tip
        self.assertEqual(tip.name, "joined")
        self.assertNotEqual(graph.nodes[tip.node].kind, "unknown")

    def test_notebook_cells_are_named_in_the_tip(self):
        graph = graph_of(PRELUDE + "df = spark.table('t')\ndf.count()\ndf.show()\n")
        for node in graph.nodes.values():
            node.location = replace(node.location, cell=3)
        self.assertIn(
            "after cell 3 L4 (before count() at cell 3 L5)", receipt_lines(graph)[1]
        )


class ReceiptRenderingTests(unittest.TestCase):
    def test_text_shows_receipt_under_the_headline(self):
        lines = render_text(graph_of(ETL, "etl.py")).splitlines()
        self.assertTrue(lines[0].startswith("etl.py  2 inputs"))
        self.assertTrue(lines[1].startswith("  Receipt: reads orders 3×"))
        self.assertTrue(lines[2].startswith("  Tip: cache `enriched`"))
        self.assertEqual(lines[3], "")

    def test_ascii_output_stays_ascii(self):
        output = render_text(graph_of(ETL), ascii_only=True)
        self.assertTrue(output.isascii(), output)
        self.assertIn("Tip: cache `enriched`", output)

    def test_markdown_lists_the_receipt_and_mermaid_title_is_unchanged(self):
        output = render_markdown(graph_of(ETL, "etl.py"))
        self.assertIn("\n\n- Receipt: reads orders 3×", output)
        self.assertIn("\n- Tip: cache `enriched`", output)
        self.assertNotIn("Receipt", render_mermaid(graph_of(ETL, "etl.py")))


if __name__ == "__main__":
    unittest.main()
