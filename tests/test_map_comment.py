# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""The pull request comment example: its pinned actions and its inline assembler."""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / ".github/examples/torchlight-map-comment.yml"
LIMIT = 65_536


def assembler() -> str:
    text = EXAMPLE.read_text(encoding="utf-8")
    block = re.search(r"<<'PY'\n(.*?)\n\s*PY\n", text, re.S).group(1)
    indent = re.match(r" *", block).group(0)
    return "\n".join(line.removeprefix(indent) for line in block.splitlines())


def section(name: str, size: int = 0) -> str:
    return f"#### `{name}`\n\n**1 input**\n\n```mermaid\nflowchart\n{'x' * size}\n```"


class MapCommentTests(unittest.TestCase):
    def run_assembler(self, files: dict[str, str]) -> tuple[Path, Path]:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        for name, content in files.items():
            (tmp / name).write_text(content, encoding="utf-8")
        subprocess.run(
            [sys.executable, "-c", assembler(), str(tmp), "https://run/1"],
            check=True,
        )
        return tmp / "comment.md", tmp

    def test_pins_match_ci_and_permissions_are_minimal(self) -> None:
        example = EXAMPLE.read_text(encoding="utf-8")
        ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        for action in ("actions/checkout", "actions/setup-python"):
            pin = re.search(rf"{action}@\w+ # v[\d.]+", example).group(0)
            self.assertIn(pin, ci)
        self.assertNotIn("pull_request_target", example.split("\nname:")[1])
        self.assertIn("pull-requests: write", example)
        self.assertNotIn("persist-credentials: true", example)
        self.assertRegex(example, r"torchlight-spark==\d+\.\d+\.\d+")

    def test_maps_become_one_marked_comment(self) -> None:
        comment, tmp = self.run_assembler(
            {"00001.md": section("a.py"), "00002.md": section("b.py")}
        )
        text = comment.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- torchlight-map -->\n"))
        self.assertIn("a.py", text)
        self.assertIn("b.py", text)
        self.assertEqual((tmp / "flow").read_text(), "true")

    def test_files_without_flow_are_left_out(self) -> None:
        comment, tmp = self.run_assembler(
            {
                "00001.md": "<!-- c.py: no Spark DataFrame flow found -->\n",
                "00002.md": section("b.py"),
            }
        )
        text = comment.read_text(encoding="utf-8")
        self.assertNotIn("c.py", text)
        self.assertIn("b.py", text)

    def test_no_flow_says_so(self) -> None:
        comment, tmp = self.run_assembler({"00001.md": "<!-- x -->\n"})
        self.assertIn("No Spark DataFrame flow", comment.read_text(encoding="utf-8"))
        self.assertEqual((tmp / "flow").read_text(), "false")

    def test_empty_change_set_says_so(self) -> None:
        comment, tmp = self.run_assembler({})
        self.assertIn("No Spark DataFrame flow", comment.read_text(encoding="utf-8"))

    def test_long_output_is_cut_between_files_and_summary_is_full(self) -> None:
        files = {f"{n:05d}.md": section(f"f{n}.py", 20_000) for n in range(1, 6)}
        comment, tmp = self.run_assembler(files)
        text = comment.read_text(encoding="utf-8")
        self.assertLess(len(text), LIMIT)
        self.assertIn("more file(s) not shown", text)
        self.assertIn("https://run/1", text)
        # No half-cut diagram: fences stay balanced.
        self.assertEqual(text.count("```") % 2, 0)
        summary = (tmp / "summary.md").read_text(encoding="utf-8")
        for n in range(1, 6):
            self.assertIn(f"f{n}.py", summary)

    def test_one_oversized_file_still_fits(self) -> None:
        comment, _ = self.run_assembler({"00001.md": section("big.py", 80_000)})
        text = comment.read_text(encoding="utf-8")
        self.assertLess(len(text), LIMIT)
        self.assertIn("1 more file(s) not shown", text)


if __name__ == "__main__":
    unittest.main()
