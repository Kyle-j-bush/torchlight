# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""Immutable Spark facts, exported through version 1 of torchlight.plugins."""

from dataclasses import dataclass, field

from torchlight.diagnostics import Location


@dataclass(frozen=True)
class Value:
    kind: str
    origin: str
    row_limit: int | None = None
    single_partition: Location | None = None
    # Identity on entry to a possibly repeated loop. Fresh reads drop it.
    loop_origins: frozenset[tuple[int, str]] = frozenset()
    single_partition_method: str = "coalesce"
    # Internal to `torchlight map`: which recorded step produced this value.
    # Not compared, so it never changes how values merge or what detectors see.
    flow_node: int | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class CallFacts:
    receiver: Value
    method: str
    terminal_write: bool = False
    carries_loop_frame: bool = False
