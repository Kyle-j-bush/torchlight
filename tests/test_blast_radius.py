# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

import contextlib
import io
import json

from test_git import GitRepository

from torchlight.cli import main

JOB = """\
from pyspark.sql import SparkSession
spark = SparkSession.builder.getOrCreate()
df = spark.table("source")
left = df.filter("ready")
left = left.select("id")
left.write.csv("s3://reports/daily")
df.toPandas()
df.count()
df.createOrReplaceTempView("events")
"""


class BlastRadiusTests(GitRepository):
    def setUp(self):
        super().setUp()
        self.write("job.py", JOB)
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()

    def cli(self, *args, ref=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            contextlib.chdir(self.root),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            status = main(["map", "--blast-radius", ref or self.base, *args])
        return status, stdout.getvalue(), stderr.getvalue()

    def report(self, *args, ref=None):
        status, stdout, stderr = self.cli(*args, ref=ref)
        self.assertEqual((status, stderr), (0, ""))
        return stdout

    def test_input_change_reaches_all_outputs_and_runs(self):
        self.write("job.py", JOB.replace('"source"', '"other"'))
        self.assertEqual(
            self.report("job.py"),
            "This change touches 1 step in job.py and affects 3 outputs and 3 runs.\n"
            "\n"
            "- csv s3://reports/daily (L6)\n"
            "- toPandas() → driver (L7)\n"
            "- temp view events (L9)\n",
        )

    def test_branch_change_highlights_only_its_downstream_path(self):
        self.write("job.py", JOB.replace('select("id")', 'select("name")'))
        markdown = self.report("--format", "markdown", "job.py")
        summary, mermaid = markdown.split("```mermaid\n", 1)
        self.assertIn("affects 1 output and 1 run.", summary)
        self.assertIn("- <code>csv s3://reports/daily</code> (L6)", summary)
        self.assertNotIn("toPandas", summary)
        self.assertIn(":::step", mermaid)  # The preceding filter stays separate.
        self.assertIn(":::touched", mermaid)
        self.assertIn(":::downstream", mermaid)
        self.assertIn("n3 ==> n4", mermaid)
        self.assertIn("n1 --> n5", mermaid)
        self.assertIn("classDef touched", mermaid)
        self.assertIn("classDef downstream", mermaid)

    def test_comment_and_whitespace_outside_nodes_are_quiet(self):
        self.write(
            "job.py",
            JOB.replace("df = spark.table", "# explanation\n\ndf = spark.table"),
        )
        self.assertEqual(self.report("."), "No changed Spark flow found.\n")

    def test_deletion_touches_the_following_line(self):
        self.write("job.py", JOB.replace('left = left.select("id")\n', ""))
        self.assertEqual(
            self.report("job.py"),
            "This change touches 1 step in job.py and affects 1 output and 1 run.\n"
            "\n"
            "- csv s3://reports/daily (L5)\n",
        )

    def test_deletion_at_eof_touches_the_last_surviving_line(self):
        self.write("job.py", JOB.rsplit("df.createOrReplaceTempView", 1)[0])
        self.assertIn(
            "1 step in job.py and affects 0 outputs and 1 run.", self.report(".")
        )

    def test_multiline_hunk_overlaps_a_node_that_starts_earlier(self):
        multiline = JOB.replace(
            'left.select("id")', 'left.select(\n    "id",\n    "date",\n)'
        )
        self.write("job.py", multiline)
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()
        self.write(
            "job.py", multiline.replace('"id",\n    "date",', '"name",\n    "time",')
        )
        self.assertIn("affects 1 output and 1 run.", self.report("job.py"))

    def test_untracked_file_touches_the_whole_flow_and_plain_file_is_omitted(self):
        self.write("jobs/new.py", JOB)
        self.write("jobs/plain.py", "print('hello')\n")
        output = self.report("jobs", ".", "jobs/new.py")
        self.assertEqual(output.count("jobs/new.py"), 1)
        self.assertIn("7 steps in jobs/new.py and affects 3 outputs", output)
        self.assertNotIn("plain.py", output)

    def test_notebook_metadata_change_touches_all_cells(self):
        cells = [{"cell_type": "code", "source": JOB}]
        self.write("job.ipynb", json.dumps({"cells": cells}))
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()
        self.write(
            "job.ipynb", json.dumps({"cells": cells, "metadata": {"changed": True}})
        )
        output = self.report("job.ipynb")
        self.assertIn("7 steps in job.ipynb and affects 3 outputs", output)
        self.assertIn("toPandas() → driver (cell 1 L7)", output)

    def test_staged_rename_uses_original_file_and_ignores_external_helpers(self):
        self.git("mv", "job.py", "renamed.py")
        self.assertEqual(
            self.report("job.py", "renamed.py"), "No changed Spark flow found.\n"
        )
        self.git("config", "filter.mark.clean", "echo ran > marker")
        self.git("config", "diff.mark.command", "echo ran > marker")
        self.git("config", "diff.mark.textconv", "echo ran > marker")
        self.write(".gitattributes", "*.py filter=mark diff=mark\n")
        self.write("renamed.py", JOB.replace('select("id")', 'select("name")'))
        self.assertIn("1 step in renamed.py and affects 1 output", self.report("."))
        self.assertFalse((self.root / "marker").exists())

    def test_errors_exit_two_and_preserve_other_results(self):
        self.write("bad.py", "?\n")
        self.write("new.py", JOB)
        status, stdout, stderr = self.cli(".")
        self.assertEqual(status, 2)
        self.assertIn("7 steps in new.py", stdout)
        self.assertIn("bad.py:", stderr)
        status, _, stderr = self.cli(".", ref="missing-ref")
        self.assertEqual(status, 2)
        self.assertIn("Git comparison error", stderr)
