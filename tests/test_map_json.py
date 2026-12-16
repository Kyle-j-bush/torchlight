# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from tests.test_map import ETL, PRELUDE
from torchlight.cli import main

FILE_KEYS = [
    "path",
    "headline",
    "counts",
    "inputs",
    "shuffles",
    "runs",
    "outputs",
    "unknowns",
    "recomputed",
]
COUNT_KEYS = [
    "inputs",
    "outputs",
    "shuffles",
    "runs",
    "loop_runs",
    "unknown",
    "max_reads",
]


class MapJsonTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name: str, source: str) -> Path:
        path = self.root / name
        path.write_text(source, encoding="utf-8")
        return path

    def run_json(self, *paths):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = main(["map", "--no-config", "--format", "json", *map(str, paths)])
        return status, json.loads(stdout.getvalue()), stderr.getvalue()

    def test_example_summary(self):
        status, document, stderr = self.run_json(self.write("etl.py", ETL))
        self.assertEqual((status, stderr, document["errors"]), (0, "", []))
        self.assertEqual(document["schema_version"], 1)
        (item,) = document["files"]
        self.assertEqual(
            item["headline"],
            "2 inputs -> 2 outputs - 3 shuffles - 3 runs - inputs read up to 3x",
        )
        self.assertEqual(
            item["counts"],
            {
                "inputs": 2,
                "outputs": 2,
                "shuffles": 3,
                "runs": 3,
                "loop_runs": 0,
                "unknown": 0,
                "max_reads": 3,
            },
        )
        self.assertEqual(
            [(i["name"], i["line"], i["reads"]) for i in item["inputs"]],
            [("orders", 4, 3), ("customers", 5, 3)],
        )
        self.assertEqual([s["line"] for s in item["shuffles"]], [6, 9, 11])
        self.assertEqual([r["line"] for r in item["runs"]], [8, 10, 12])
        self.assertEqual([o["line"] for o in item["outputs"]], [10, 12])
        self.assertEqual(
            item["recomputed"], [{"name": "enriched", "line": 7, "runs": 3}]
        )

    def test_schema_shape_is_stable(self):
        _, document, _ = self.run_json(self.write("etl.py", ETL))
        self.assertEqual(list(document), ["schema_version", "files", "errors"])
        (item,) = document["files"]
        self.assertEqual(list(item), FILE_KEYS)
        self.assertEqual(list(item["counts"]), COUNT_KEYS)
        self.assertEqual(
            list(item["inputs"][0]), ["label", "line", "name", "cell", "reads"]
        )
        self.assertEqual(list(item["shuffles"][0]), ["label", "line"])
        self.assertEqual(list(item["runs"][0]), ["label", "line", "in_loop"])
        self.assertEqual(list(item["recomputed"][0]), ["name", "line", "runs"])

    def test_output_is_deterministic(self):
        a, b = self.write("a.py", ETL), self.write("b.py", ETL)
        first = self.run_json(b, a)[1]
        self.assertEqual(first, self.run_json(a, b)[1])
        self.assertEqual([f["path"] for f in first["files"]], sorted([str(a), str(b)]))

    def test_many_files_and_loop_runs_and_unknowns(self):
        loop = PRELUDE + (
            'df = spark.read.parquet("in")\n'
            "for i in range(3):\n"
            "    df.count()\n"
            "df = helper(df)\n"
        )
        a, b = self.write("a.py", ETL), self.write("b.py", loop)
        _, document, _ = self.run_json(self.root)
        self.assertEqual([f["path"] for f in document["files"]], [str(a), str(b)])
        second = document["files"][1]
        self.assertEqual(second["counts"]["loop_runs"], 1)
        self.assertEqual(second["runs"][0]["in_loop"], True)
        self.assertEqual(second["counts"]["unknown"], 1)
        self.assertEqual(len(second["unknowns"]), 1)

    def test_explicit_file_without_flow_is_listed_empty(self):
        empty = self.write("plain.py", "x = 1\n")
        _, document, _ = self.run_json(empty)
        (item,) = document["files"]
        self.assertEqual(item["path"], str(empty))
        self.assertEqual(list(item), FILE_KEYS)
        self.assertEqual(set(item["counts"].values()), {0})
        self.assertEqual(item["inputs"], [])

    def test_directory_skips_files_without_flow(self):
        self.write("plain.py", "x = 1\n")
        _, document, _ = self.run_json(self.root)
        self.assertEqual(document, {"schema_version": 1, "files": [], "errors": []})

    def test_parse_error_is_in_errors_and_stderr(self):
        good = self.write("etl.py", ETL)
        bad = self.write("bad.py", "def (:\n")
        status, document, stderr = self.run_json(good, bad)
        self.assertEqual(status, 2)
        self.assertEqual(len(document["files"]), 1)
        self.assertEqual(len(document["errors"]), 1)
        self.assertIn("bad.py", document["errors"][0])
        self.assertIn(document["errors"][0], stderr)

    def test_missing_path_is_an_error(self):
        status, document, stderr = self.run_json(self.root / "nope.py")
        self.assertEqual(status, 2)
        self.assertEqual(document["files"], [])
        self.assertIn("no such file", document["errors"][0])
        self.assertIn("no such file", stderr)


if __name__ == "__main__":
    unittest.main()
