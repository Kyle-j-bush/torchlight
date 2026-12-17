# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""Read-only Git-base discovery; no checkouts, network requests, or source execution."""

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from torchlight.identity import project_path

MINIMUM_GIT = (2, 45)
HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


class GitError(ValueError):
    """An incomplete comparison must never be presented as a clean scan."""


def require_supported_git(root: Path = Path(".")) -> None:
    """Fail explicitly when Git cannot honor --no-lazy-fetch (added in Git 2.44)."""
    required = "Git comparison requires Git {}.{} or newer".format(*MINIMUM_GIT)
    try:
        output = _git(root, "version")
    except GitError as exc:
        if "no-lazy-fetch" in str(exc):
            raise GitError(
                f"{required}; the installed Git does not support --no-lazy-fetch"
            ) from None
        raise
    match = re.match(rb"git version (\d+)\.(\d+)", output)
    if match and (int(match[1]), int(match[2])) < MINIMUM_GIT:
        raise GitError(f"{required}; found {output.decode().strip()}")


def _git(root: Path, *arguments: str, no_index: bool = False) -> bytes:
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}
    if no_index:
        env["GIT_ATTR_NOSYSTEM"] = "1"
        env.pop("GIT_DIFF_OPTS", None)
    try:
        result = subprocess.run(
            [
                "git",
                "--no-lazy-fetch",
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=false",
                *arguments,
            ],
            cwd=root,
            env=env,
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(str(exc)) from exc
    # diff --no-index exits 1 for differences, but also for some read errors.
    if result.returncode and not (
        no_index and result.returncode == 1 and not result.stderr
    ):
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(
            message or f"git {arguments[0]} failed (exit {result.returncode})"
        )
    return result.stdout


@dataclass(frozen=True)
class PreviousSource:
    name: str
    blob: str


@dataclass(frozen=True)
class GitComparison:
    root: Path
    base: str
    changes: dict[str, PreviousSource | None]
    deleted: frozenset[str]
    removed: dict[str, PreviousSource]  # Regular deletions only, not rename origins.

    @classmethod
    def from_ref(cls, root: Path, ref: str) -> "GitComparison":
        if not isinstance(ref, str):
            raise TypeError("changed_from must be a string")
        if not ref.strip() or "\x00" in ref:
            raise ValueError("changed_from must be a nonempty Git revision")
        require_supported_git(root)
        root = Path(
            os.fsdecode(_git(root, "rev-parse", "--show-toplevel").removesuffix(b"\n"))
        )
        if _git(root, "rev-parse", "--is-shallow-repository").strip() == b"true":
            raise GitError(
                "shallow repository: fetch full history (fetch-depth: 0 in CI)"
            )
        if _git(root, "ls-files", "--unmerged", "-z"):
            raise GitError("unresolved merge conflicts; resolve the index first")
        if any(
            entry and (entry[:1].islower() or entry[:1] == b"S")
            for entry in _git(root, "ls-files", "-v", "-z").split(b"\x00")
        ):
            raise GitError(
                "skip-worktree/assume-unchanged entries require a full, ordinary checkout"
            )
        target = _git(
            root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"
        )
        bases = _git(
            root, "merge-base", "--all", target.decode().strip(), "HEAD"
        ).splitlines()
        if len(bases) != 1:
            raise GitError("comparison requires exactly one merge base")
        base = bases[0].decode()

        # Raw diffs still use clean filters. Disable them as well as external diff,
        # textconv, and fsmonitor so repository configuration cannot execute code.
        filters = {
            key.rsplit(".", 1)[0]
            for entry in _git(root, "config", "--null", "--list").split(b"\x00")
            if (key := os.fsdecode(entry.split(b"\n", 1)[0])).startswith("filter.")
            and key.rsplit(".", 1)[-1] in {"clean", "process", "required"}
        }
        options = []
        for name in sorted(filters):
            for key, value in (("clean", ""), ("process", ""), ("required", "false")):
                options.extend(("-c", f"{name}.{key}={value}"))
        records = iter(
            _git(
                root,
                *options,
                "diff",
                "--raw",
                "-z",
                "--no-abbrev",
                "--find-renames=50%",
                "--no-ext-diff",
                "--no-textconv",
                base,
                "--",
            ).split(b"\x00")
        )
        changes: dict[str, PreviousSource | None] = {}
        deleted: set[str] = set()
        removed: dict[str, PreviousSource] = {}
        for record in records:
            if not record:
                continue
            old_mode, _, old_blob, _, status = record.split()
            name = os.fsdecode(next(records))
            previous = (
                PreviousSource(name, old_blob.decode())
                if old_mode in {b":100644", b":100755"}
                else None
            )
            if status.startswith(b"R"):
                deleted.add(name)
                name = os.fsdecode(next(records))
            if status == b"D":
                deleted.add(name)
                if previous is not None:
                    removed[name] = previous
            elif status == b"U":
                raise GitError(f"{name}: unresolved merge conflict")
            else:
                changes[name] = previous
        # shortcut: unstaged moves to untracked names are additions; stage the move
        # to enable Git's similarity-based rename matching.
        for name in _git(
            root, "ls-files", "--others", "--exclude-standard", "-z"
        ).split(b"\x00"):
            if name:
                changes[os.fsdecode(name)] = None
        return cls(root, base, changes, frozenset(deleted), removed)

    def previous_source(self, name: str) -> bytes | None:
        previous = self.removed.get(name) or self.changes[name]
        return (
            None
            if previous is None
            else _git(self.root, "cat-file", "blob", previous.blob)
        )

    def changed_lines(self, name: str) -> tuple[tuple[int, int], ...] | None:
        """Inclusive current line ranges, or None when the whole file is new."""
        previous = self.previous_source(name)
        if previous is None:
            return None
        current = (
            (self.root / name)
            .read_bytes()
            .replace(b"\r\n", b"\n")
            .replace(b"\r", b"\n")
        )
        previous = previous.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        # Diff snapshots outside the repository so attributes cannot apply clean
        # filters or change line numbering. The base blob also works for renames.
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            (scratch / "base").write_bytes(previous)
            (scratch / "current").write_bytes(current)
            diff = _git(
                scratch,
                "--git-dir=missing",
                "-c",
                f"core.attributesFile={os.devnull}",
                "-c",
                "core.autocrlf=false",
                "diff",
                "--no-index",
                "--no-ext-diff",
                "--no-textconv",
                "--no-color",
                "--text",
                "--unified=0",
                "--inter-hunk-context=0",
                "--",
                "base",
                "current",
                no_index=True,
            )
        ranges = []
        last_line = len(current.splitlines())
        for match in HUNK.finditer(diff):
            start, count = int(match[1]), int(match[2] or b"1")
            if count:
                ranges.append((start, start + count - 1))
            elif last_line:
                # Empty new ranges point just before the next surviving line.
                anchor = min(start + 1, last_line)
                ranges.append((anchor, anchor))
        return tuple(ranges)

    def name(self, path: Path) -> str:
        try:
            name = Path(os.path.abspath(path)).relative_to(self.root).as_posix()
        except ValueError:
            name = project_path(path, self.root)
        if name is None:
            raise GitError("comparison inputs must be inside the Git repository")
        candidate = self.root / name
        for ancestor in (candidate, *candidate.parents):
            if ancestor == self.root:
                break
            if ancestor.is_symlink():
                raise GitError("Git comparison does not follow symlinks")
            if ancestor.is_dir() and (ancestor / ".git").exists():
                raise GitError("scan nested repositories/submodules separately")
        return name
