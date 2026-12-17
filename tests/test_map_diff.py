# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

import contextlib
import io
import json
import os

from test_git import GitRepository
from test_map import ETL

from torchlight.cli import main

READ = 'orders = spark.table("sales.orders")\n'
WRITE = 'orders.write.parquet("out")\n'
JOB = READ + "orders.count()\n" + WRITE


class MapDiffTests(GitRepository):
    def setUp(self):
        super().setUp()
        self.write("job.py", JOB)
        self.commit()

    def diff(self, *args, ref="HEAD", status=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            contextlib.chdir(self.root),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            result = main(
                ["map", "--changed-from", ref, "--assume-spark-session", "spark", *args]
            )
        self.assertEqual(result, status, stderr.getvalue())
        if status:
            return stderr.getvalue()
        self.assertEqual(stderr.getvalue(), "")
        return stdout.getvalue()

    def test_unchanged_files_are_not_parsed(self):
        self.write("broken.py", "invalid(")
        self.commit()
        self.assertEqual(self.diff("."), "No structural changes.\n")

    def test_moved_calls_and_renamed_file_match_without_line_or_node_ids(self):
        self.git("mv", "job.py", "moved.py")
        self.write("moved.py", "\n# header\n" + READ + WRITE + "orders.count()\n")
        self.assertEqual(self.diff("."), "moved.py: no structural changes\n")

    def test_added_shuffle_input_and_run(self):
        self.write(
            "job.py",
            JOB + 'refunds = spark.table("crm.refunds")\n'
            'orders.groupBy("day").count().show()\n',
        )
        output = self.diff("job.py", ".")
        self.assertEqual(output.count("job.py"), 1)
        self.assertIn("inputs 1 → 2 · shuffles 0 → 1 · runs 2 → 3", output)
        self.assertIn("inputs read up to 2× → 3×", output)
        self.assertNotIn("outputs", output)
        self.assertIn("+ input: refunds = table crm.refunds at L4", output)
        self.assertIn("+ shuffle: groupBy day → count at L5", output)
        self.assertIn("+ run: show() at L5", output)
        self.assertTrue(self.diff("--ascii", ".").isascii())

    def test_removed_write(self):
        self.write("job.py", "\n\n" + JOB.removesuffix(WRITE))
        output = self.diff(".")
        self.assertIn("outputs 1 → 0 · runs 2 → 1", output)
        self.assertIn("- output: parquet out at L3", output)
        self.assertNotIn("count()", output)

    def test_new_file_and_deleted_file_in_missing_directory(self):
        path = self.write("old/job.py", JOB)
        self.commit()
        path.unlink()
        path.parent.rmdir()
        self.write("added.py", READ)
        output = self.diff("old", "old/job.py")
        self.assertEqual(output.count(os.path.join("old", "job.py")), 1)
        self.assertIn("inputs 1 → 0 · outputs 1 → 0", output)
        self.assertIn("- input: orders = table sales.orders", output)
        self.assertIn("- output: parquet out", output)
        self.assertNotIn("added.py", output)
        output = self.diff(".")
        self.assertIn("added.py  inputs 0 → 1", output)
        self.assertIn("+ input: orders = table sales.orders", output)
        self.assertNotIn("\njob.py", output)

    def test_duplicate_runs_match_once_and_prefer_the_same_parent(self):
        self.write("job.py", JOB + "orders.count()\n")
        self.assertEqual(self.diff(".").count("+ run: count()"), 1)
        self.write("job.py", JOB.replace(READ, READ + "orders.distinct().count()\n"))
        self.assertIn("+ run: count() at L2", self.diff("."))

    def test_distinct_and_cache_do_not_replace_the_rest_of_the_pipeline(self):
        source = "\n\n\n" + ETL
        self.write("job.py", source)
        self.commit()
        changed = source.replace(
            'spark.table("crm.customers")', 'spark.table("crm.customers").distinct()'
        ).replace("print(enriched", "enriched = enriched.cache()\nprint(enriched")
        self.write("job.py", changed)
        self.assertEqual(
            self.diff("."),
            "job.py  shuffles 3 → 4 · inputs read up to 3× → 1×\n"
            "  + shuffle: customers = distinct at L8\n"
            "  + cache: enriched at L11\n",
        )
        diagram = self.diff("--format", "mermaid", ".")
        self.assertNotIn("classDef removed", diagram)
        distinct = next(line for line in diagram.splitlines() if "+ distinct" in line)
        node = distinct.split("{")[0].strip()
        self.assertIn(f"  class {node} added", diagram.splitlines())

    def test_filter_in_the_middle_of_a_chain_is_the_only_added_step(self):
        source = READ + 'orders.select("day").orderBy("day").limit(5).show()\n'
        self.write("job.py", source)
        self.commit()
        self.write("job.py", source.replace(".orderBy", '.filter("paid").orderBy'))
        self.assertEqual(
            self.diff(".").splitlines()[1:], ["  + step: filter paid at L2"]
        )

    def test_removing_join_and_input_keeps_downstream_calls(self):
        self.write("job.py", ETL)
        self.commit()
        changed = ETL.replace('customers = spark.table("crm.customers")\n', "")
        self.write(
            "job.py", changed.replace('orders.join(customers, "customer_id")', "orders")
        )
        self.assertEqual(
            self.diff(".").splitlines()[1:],
            [
                "  - input: customers = table crm.customers · read 3× at L5",
                "  - shuffle: enriched = join customers on customer_id at L6",
            ],
        )

    def test_cache_method_changes_report_both_calls_at_their_own_lines(self):
        self.write("job.py", READ + "orders.persist()\n")
        self.commit()
        self.write("job.py", READ + "\norders.checkpoint()\n")
        self.assertEqual(
            self.diff(".").splitlines()[1:],
            ["  + checkpoint: orders at L3", "  - persist: orders at L2"],
        )

    def test_retargeted_run_shows_reads_when_max_is_unchanged(self):
        inputs = READ + 'refunds = spark.table("refunds")\n'
        self.write("job.py", inputs + "orders.count()\n")
        self.commit()
        self.write("job.py", inputs + "refunds.count()\n")
        self.assertEqual(
            self.diff(".").splitlines()[1:],
            ["  reads: orders 1× → 0×", "  reads: refunds 0× → 1×"],
        )

    def test_summary_prioritizes_notable_changes_before_truncating(self):
        self.write(
            "new.py",
            JOB + "orders.cache()\n" + "orders.limit(1)\n" * 8 + "orders.distinct()\n",
        )
        lines = self.diff("new.py").splitlines()
        self.assertEqual(
            [line.split(":")[0].strip() for line in lines[1:6]],
            ["+ input", "+ shuffle", "+ run", "+ output", "+ cache"],
        )
        self.assertEqual(lines[-1], "  … 5 more")

    def test_renamed_dataframe_changes_identity_even_when_counts_match(self):
        renamed = JOB.replace("orders =", "sales =").replace("orders.", "sales.")
        self.write("job.py", renamed)
        output = self.diff(".")
        self.assertIn("- input: orders = table sales.orders", output)
        self.assertIn("+ input: sales = table sales.orders", output)
        self.assertNotIn("runs ", output)

    def test_directory_skips_ignored_and_excluded_files_on_both_sides(self):
        self.write("generated/old.py", "invalid(")
        self.commit()
        self.git("rm", "generated/old.py")
        self.write("pyproject.toml", '[tool.torchlight]\nexclude = ["generated/**"]\n')
        self.write("generated/new.py", "invalid(")
        self.write(".gitignore", "ignored.py\n")
        self.write("ignored.py", JOB)
        self.write(".venv/setup.py", JOB)
        self.assertEqual(self.diff("."), "No structural changes.\n")

    def test_cache_changes_reads_without_adding_or_removing_runs(self):
        self.write("job.py", JOB.replace(READ, READ + "orders.cache()\n"))
        output = self.diff(".")
        self.assertIn("inputs read up to 2× → 1×", output)
        self.assertNotIn("run:", output)

    def test_diagram_connects_old_and_new_nodes_to_shared_input(self):
        self.write("job.py", JOB.replace(WRITE, "orders.show()\n"))
        for fmt in ("mermaid", "markdown"):
            output = self.diff("--format", fmt, ".")
            self.assertEqual(output.count("flowchart TD"), 1)
            self.assertIn("outputs 1 → 0", output)
            self.assertIn("+ show()", output)
            self.assertIn("- parquet out", output)
            self.assertIn("classDef added", output)
            self.assertRegex(output, r"classDef removed .*stroke-dasharray")
            self.assertEqual(output.count("n1 -->"), 3)
        self.assertIn("```mermaid", output)
        self.assertIn("- output: parquet out at L3", output)

    def test_notebook_state_and_inserted_cells(self):
        def notebook(*sources):
            return json.dumps(
                {"cells": [{"cell_type": "code", "source": s} for s in sources]}
            )

        self.write("job.ipynb", notebook(READ, WRITE))
        self.commit()
        self.write("job.ipynb", notebook(READ, "# note", WRITE, "orders.show()"))
        output = self.diff(".")
        self.assertIn("+ run: show() at cell 4 L1", output)
        self.assertNotIn("parquet", output)

    def test_bad_ref_missing_path_and_invalid_snapshots_are_errors(self):
        self.assertIn("Git comparison error", self.diff(".", ref="missing", status=2))
        self.assertIn("no such file", self.diff("absent.py", status=2))
        self.write("broken.py", "invalid(")
        self.commit()
        self.write("broken.py", JOB)
        self.write("job.py", "invalid(")
        errors = self.diff(".", status=2)
        self.assertIn("Git base", errors)
        self.assertIn("broken.py", errors)
        self.assertIn("job.py", errors)
