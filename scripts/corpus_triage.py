# Copyright 2026 Kyle Bush
# SPDX-License-Identifier: Apache-2.0

"""Agent pre-triage for corpus/findings.csv: suggestions, not ground truth.

Each entry: finding id -> (pattern, suggested label, confidence, one-line reason).
Labels: useful | noise | wrong. `wrong` = the warning's premise is false (the
result is provably small or not data); `noise` = technically correct but not
worth a reviewer's attention. scripts/run_corpus.py fills the suggested_*
columns from this table; the maintainer's `label` and `note` are never touched.
"""

PATTERNS = {
    "sql-metadata": "TL001 on spark.sql(SHOW/DESCRIBE/VACUUM ...).collect()",
    "sql-single-row": "TL001 on spark.sql(SELECT COUNT(*) ... | ... LIMIT n)",
    "literal-dataframe": "TL001 on createDataFrame(<literal rows>).collect()",
    "collect-distinct-keys": "TL001 collecting distinct keys/IDs to drive Python",
    "helper-global-aggregate": "TL001 on select(*aggregates).collect() via helper",
    "small-config-file": "TL001 collecting a small schema/config file",
    "conversion-helper": "TL001 toPandas() in a conversion or plotting helper",
    "single-file-export": "TL002 coalesce(1) single-file CSV export",
    "loop-over-schema": "TL003 withColumn in a loop over schema fields",
    "notebook-plot-topandas": "TL001 toPandas() of a notebook DataFrame to plot it",
    "grouped-low-cardinality": "TL001 collecting groupBy(<few categories>).count()",
}

TRIAGE = {
    # sql-metadata: result is catalog metadata, sized by tables/columns/commits.
    "526a121265": ("sql-metadata", "noise", "high", "SHOW TABLES: catalog listing, sized by table count, not data"),
    "d10562ba3e": ("sql-metadata", "noise", "high", "SHOW TBLPROPERTIES: a handful of key/value rows"),
    "7afbeaf794": ("sql-metadata", "wrong", "medium", "VACUUM without DRY RUN returns one row (the table path)"),
    "e41b6f5609": ("sql-metadata", "noise", "medium", "DESCRIBE HISTORY: one row per commit; small here, could be thousands on a long-lived table"),
    "6b6d7ebc9b": ("sql-metadata", "noise", "medium", "DESCRIBE HISTORY via a variable; same as above, test code"),
    "504698316b": ("sql-metadata", "noise", "high", "DESCRIBE FORMATTED: one row per column plus table info"),
    "abf22d9fbd": ("sql-metadata", "noise", "high", "DESCRIBE EXTENDED filtered to one property row"),
    "b019581548": ("sql-metadata", "noise", "high", "DESCRIBE: one row per column"),
    "bf0a213231": ("sql-metadata", "noise", "high", "DESCRIBE FORMATTED: one row per column plus table info"),
    # sql-single-row: the SQL text itself bounds the result.
    "c2a6309b8c": ("sql-single-row", "wrong", "high", "global COUNT(*) with no GROUP BY returns exactly one row"),
    "a4ed16eef2": ("sql-single-row", "wrong", "high", "global COUNT(*) with no GROUP BY returns exactly one row"),
    "42c9f52091": ("sql-single-row", "wrong", "high", "global count(*) with no GROUP BY returns exactly one row"),
    "a48e8603a1": ("sql-single-row", "wrong", "high", "SQL ends in LIMIT 1; only DataFrame .limit() is recognized"),
    "500a2f6907": ("sql-single-row", "wrong", "high", "SQL ends in LIMIT 1; only DataFrame .limit() is recognized"),
    # literal-dataframe: rows are written out in the source.
    "4b1aa9c4a7": ("literal-dataframe", "wrong", "high", "createDataFrame([]) is empty; nothing to materialize"),
    "b59b93eae5": ("literal-dataframe", "wrong", "high", "createDataFrame with one literal row"),
    # Library code where the size depends on caller data: genuinely uncertain.
    "974e8b1fc7": ("collect-distinct-keys", "noise", "low", "collects distinct tenant IDs to loop per tenant; small unless tenant count explodes"),
    "ab9333aa9e": ("collect-distinct-keys", "noise", "low", "collects distinct map keys to build columns; unbounded for high-cardinality keys in a public helper"),
    "cdb1f1b7dc": ("helper-global-aggregate", "wrong", "medium", "select(*aggregate exprs) is a global aggregate; code asserts len(rows) == 1"),
    "297e3c9e4c": ("small-config-file", "noise", "medium", "reads a user-supplied schema CSV (one row per column)"),
    "b52b3fbc5e": ("conversion-helper", "noise", "low", "public toPandas wrapper; risk belongs at call sites but is unbounded"),
    "a7af97f2d6": ("conversion-helper", "noise", "high", "dev script converting benchmark results for plotting"),
    # True positives in shape; usefulness depends on intent.
    "3e21e08d8e": ("single-file-export", "useful", "medium", "canonical coalesce(1) CSV export; intentional in a book, but exactly what TL002 targets"),
    "dcc835238e": ("loop-over-schema", "useful", "medium", "nested loop re-assigns withColumn per array depth; usually few iterations"),
    "8681b75582": ("loop-over-schema", "useful", "high", "withColumn per struct/array field of an Elasticsearch schema; wide indexes grow the plan, one select() would do"),
    # Added by the platform `spark` change: DataFrames read through a notebook's predefined session.
    "3f3c045731": ("loop-over-schema", "useful", "high", "casts every column of a ~96-column CSV with withColumn in a loop; one select() would do"),
    "6c59490ccd": ("notebook-plot-topandas", "useful", "medium", "toPandas of a whole 9-column feature table just to plot; sample or aggregate first"),
    "c912021794": ("notebook-plot-topandas", "noise", "high", "toPandas of the ~1.2k-row California tobacco panel for plotting"),
    "9030453a44": ("notebook-plot-topandas", "noise", "high", "same ~1.2k-row panel, converted again for a second plot"),
    "f8d9e2c0aa": ("collect-distinct-keys", "noise", "medium", "distinct product descriptions for a word cloud; sized by catalog, not rows"),
    "100c2c224a": ("grouped-low-cardinality", "noise", "high", "groupBy(race).count(): one row per race category"),
    "d14220e24f": ("grouped-low-cardinality", "noise", "high", "groupBy(market segment).count(): five TPC-H segments; demo of shuffle partitions"),
    "ff0e85ded3": ("grouped-low-cardinality", "noise", "high", "same five-segment count with a different shuffle setting"),
    "47472b11d9": ("small-config-file", "noise", "high", "reads a data-quality rules table filtered to one dataset"),
    "3f27c45bf5": ("small-config-file", "noise", "high", "same rules-table helper in the pipeline notebook"),
}  # fmt: skip

# Look at these first: the suggestion could reasonably go either way.
LEAST_SURE = [
    "974e8b1fc7", "ab9333aa9e", "b52b3fbc5e", "cdb1f1b7dc", "3e21e08d8e",
    "dcc835238e", "7afbeaf794", "e41b6f5609", "6b6d7ebc9b", "297e3c9e4c",
]  # fmt: skip
