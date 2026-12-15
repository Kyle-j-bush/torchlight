# Real-world PySpark corpus: first run

**2026-12-14. Status: UNREVIEWED.** Every label below is a *suggestion* by one
AI agent (the same agent that then changed the rules). No human has confirmed
any of them yet. Precision figures are "suggested precision", not measured
precision, and they will change once the maintainer fills in the `label` column
of [`corpus/findings.csv`](../../corpus/findings.csv). The rules were tuned on this
same corpus, so post-fix numbers are optimistic: there is no held-out set yet
(see the [validation protocol](../../benchmarks/real-world-protocol.md)).

## Corpus

Twelve public repositories, selected on license, size and variety **before** any
Torchlight run. Only permissive licenses were accepted (checked via the GitHub API
and the LICENSE file at the pinned commit). Repos with no license or a custom
"Databricks License" (for example `spark-examples/pyspark-examples`,
`dbldatagen`, `tempo`, `delta-live-tables-notebooks`) and AGPL repos were
skipped. Full details, including the pinned SHAs, are in
[`corpus/manifest.yaml`](../../corpus/manifest.yaml).

| Repo | Kind | License | Files | Notebooks | PySpark lines |
| --- | --- | --- | ---: | ---: | ---: |
| [Nike-Inc/koheesio](https://github.com/Nike-Inc/koheesio) | production ETL framework | Apache-2.0 | 196 | 0 | 22,962 |
| [GoogleCloudPlatform/dataproc-templates](https://github.com/GoogleCloudPlatform/dataproc-templates) | production ETL templates (archived 2026) | Apache-2.0 | 140 | 9 | 11,660 |
| [aws-samples/aws-glue-samples](https://github.com/aws-samples/aws-glue-samples) | Glue ETL jobs and notebooks | MIT-0 | 67 | 21 | 6,331 |
| [microsoft/SynapseML](https://github.com/microsoft/SynapseML) | ML library and notebooks | MIT | 346 | 63 | 37,203 |
| [Azure-Samples/Synapse](https://github.com/Azure-Samples/Synapse) | Synapse notebook collection | MIT | 108 | 94 | 6,527 |
| [Data-Engineering-with-Databricks-Cookbook](https://github.com/PacktPublishing/Data-Engineering-with-Databricks-Cookbook) | Databricks notebooks, streaming | MIT | 58 | 54 | 2,595 |
| [Azure-Databricks-Cookbook](https://github.com/PacktPublishing/Azure-Databricks-Cookbook) | Databricks notebooks, streaming | MIT | 47 | 39 | 2,083 |
| [Essential-PySpark-for-Scalable-Data-Analytics](https://github.com/PacktPublishing/Essential-PySpark-for-Scalable-Data-Analytics) | course, ML feature pipelines | MIT | 30 | 16 | 1,734 |
| [Building-Modern-Data-Applications-Using-Databricks-Lakehouse](https://github.com/PacktPublishing/Building-Modern-Data-Applications-Using-Databricks-Lakehouse) | Databricks `.py` notebooks, DLT | MIT | 25 | 1 | 1,685 |
| [awslabs/python-deequ](https://github.com/awslabs/python-deequ) | data-quality library and tutorials | Apache-2.0 | 51 | 21 | 6,627 |
| [mrpowers-io/quinn](https://github.com/mrpowers-io/quinn) | PySpark helper library | Apache-2.0 | 35 | 1 | 3,645 |
| [delta-io/delta](https://github.com/delta-io/delta) | Delta Lake Python API, tests, examples | Apache-2.0 | 66 | 0 | 8,596 |
| **Total** | | | **1,169** | **319** | **111,648** |

"PySpark lines" are non-blank lines (notebook code cells only, never outputs) in
files that reference Spark. Streaming code appears in 10 repos, `pyspark.ml` in 4,
and Databricks `.py` source exports in 2.

## Method

```sh
make benchmark   # = python -m scripts.fetch_corpus && python -m scripts.run_corpus
```

- `scripts/fetch_corpus.py` shallow-fetches each repo at its pinned SHA into
  `corpus/repos/` (gitignored). The checkout is sparse (`*.py`, `*.ipynb`, license
  files), blob-filtered, hook-free, writes symlinks as plain files and skips LFS.
- `scripts/run_corpus.py` runs, per repo,
  `python -P -m torchlight --no-config --no-baseline --select TL001,...,TL005 --format {json,sarif} .`
  in a subprocess with a 600 s timeout. `-P` keeps the third-party checkout off
  `sys.path`. Corpus code is never imported or executed. It records the exit code,
  wall time, scan errors and crashes. Raw JSON, SARIF and stderr go to
  `corpus/out/` (gitignored, because they contain third-party snippets).
- No `--assume-spark-session`. The platform-provided `spark` global in notebooks
  is therefore unknown (see [known gaps](#known-gaps-likely-false-negatives)).
- Outputs: [`corpus/findings.csv`](../../corpus/findings.csv) (committed labeling
  sheet, no source text, with a permalink per finding),
  [`corpus/results.json`](../../corpus/results.json) (per-repo, per-rule counts and
  errors), and `corpus/out/findings-with-context.csv` (the same rows plus a 5-line
  snippet, local only).
- Environment: CPython 3.14.8, macOS arm64, Torchlight 0.8.0 plus this branch.

### Labels

| Label | Meaning |
| --- | --- |
| `useful` | The warning is worth a Spark reviewer's attention here. |
| `noise` | Technically correct, but not worth attention (e.g. metadata-sized result). |
| `wrong` | The premise is false: the result is provably small, or not data. |

Each row has the agent's `pattern`, `suggested_label`, `confidence`
(high/medium/low) and `suggested_reason`. The `label` and `note` columns are
blank for the maintainer. `run_corpus` keeps them across re-runs (keyed by `id`).
Findings that a later tool version stops reporting stay in the sheet with
`status=removed`, so rule changes can be audited.

## Results

### Crashes, parse errors and timeouts

No crashes and no timeouts. Wall time per repo was 0.12–1.44 s (about 4 s in
total, including interpreter start-up).

v0.8.0 reported **401 scan errors**. 393 of them were valid notebooks that Torchlight
could not handle. All are now fixed, with regression tests in
`tests/test_torchlight.py`:

| Cause | Errors | Fix |
| --- | ---: | --- |
| Scala, .NET (C#) and SQL notebooks parsed as Python (Synapse) | 383 | Skip notebooks whose `language_info.name` / `kernelspec.language` is not Python; analyze only their `%%pyspark` cells |
| `x = !gcloud ...` IPython shell assignment | 7 | Treat as an opaque assignment (`x = None`) |
| `!./start.sh \` continued onto following lines | 1 | Blank the backslash-continued lines too |
| First line of a cell indented (IPython strips it) | 1 | Strip like IPython; columns still reported as written |
| Automagic `pip install x` (no `%`) | 1 | Opaque, like `%pip` |

A hidden false negative turned up along the way: Synapse `%%pyspark` cells in
*Python* notebooks were silently skipped as an unknown cell magic. They are now
analyzed.

**8 errors remain, and they are correct.** The source really is invalid Python:
`<s3://BUCKET-NAME>` placeholders (3), prose pasted into a code cell (1), an
unterminated string (1), a dangling `.select(...)` line (1), a `...` placeholder
inside a dict literal (1), and smart quotes `“delta”` (1).

### Findings per rule

| Rule | v0.8.0 | After parse fixes | After rule fixes | Suggested useful (v0.8.0) |
| --- | ---: | ---: | ---: | ---: |
| TL001 driver collect / toPandas | 22 | 22 | **6** | 0 / 22 |
| TL002 coalesce(1) write | 1 | 1 | 1 | 1 / 1 |
| TL003 loop-carried withColumn | 2 | 2 | 2 | 2 / 2 |
| TL004 repartition(1) write | 0 | 0 | 0 | not estimable |
| TL005 list(toLocalIterator()) | 0 | 0 | 0 | not estimable |
| **Total** | **25** | **25** | **9** | **3 / 25** |

**Suggested precision (unreviewed):** 3/25 = **12%** for v0.8.0, and 3/9 = **33%**
after the rule fixes. That second number is tuned on the same data, so treat it as
an upper bound. Suggested non-useful findings per KLOC fell from 0.20 to 0.05.
The headline is low volume, not high precision: 25 findings in 112k lines, and
TL001 was almost entirely noise.

### Noisiest patterns (v0.8.0)

| # | Pattern | Findings | Suggested | Changed? |
| --- | --- | ---: | --- | --- |
| 1 | `spark.sql("SHOW / DESCRIBE / VACUUM ...").collect()` | 9 | noise (8), wrong (1) | Yes, removed |
| 2 | `spark.sql("SELECT COUNT(*) ..." or "... LIMIT 1").collect()` | 5 | wrong | Yes, removed |
| 3 | `createDataFrame([...literal rows...]).collect()` | 2 | wrong | Yes, removed |
| 4 | Library code collecting distinct keys or IDs to drive Python | 2 | noise (low confidence) | No: size depends on caller data |
| 5 | `toPandas()` in a conversion or plotting helper | 2 | noise | No |
| 6 | `select(*aggregates).collect()` built by a helper; small config-file read | 2 | wrong / noise | No: not statically provable |

Patterns 4–6 stay as warnings on purpose. Whether they are small depends on data
the analyzer cannot see, and suppressing them would mean guessing.

## Rule changes (TL001)

All changes follow from patterns 1–3, which are provable from source text alone.
Each one has a synthetic should-not-flag fixture in
[`benchmarks/cases.json`](../../benchmarks/README.md) (`corpus-*` cases) with guard
lines that must still warn:

- **SQL metadata.** `spark.sql()` with literal SQL starting with `SHOW`,
  `DESCRIBE`/`DESC`, `EXPLAIN` or `VACUUM` (not `VACUUM ... DRY RUN`, which lists
  files) is not tracked as a DataFrame. Trade-off: `SHOW PARTITIONS` on a table
  with very many partitions is also skipped.
- **SQL text bounds.** A trailing `LIMIT n` sets a row bound of n. A global
  `SELECT COUNT(...)` with no `GROUP BY`, window, set operation, `LATERAL`,
  `CUBE`/`ROLLUP` or generator sets a bound of 1. f-string values count as opaque
  text and never as a limit, so `LIMIT {n}` still warns. A `LIMIT` inside a
  subquery doesn't count either.
- **Literal rows.** `createDataFrame([...])` or `createDataFrame((...))` whose
  rows are written in the source (no `*` unpacking, comprehension or `* n`) is
  bounded by the number of rows.

Effect on the corpus: exactly the 16 triaged findings in patterns 1–3 are now
`status=removed`, and **none of the findings suggested as useful were removed**.
The 71 synthetic regression cases and the unit tests pass.

## What to label first

1. **The 10 rows tagged `[LOOK FIRST]`** in `suggested_reason`. These are the
   suggestions that could most easily be wrong:
   - TL001 `974e8b1fc7` (SynapseML, distinct tenant IDs), `ab9333aa9e` (quinn,
     distinct map keys), `b52b3fbc5e` (pydeequ, public `toPandas` wrapper),
     `cdb1f1b7dc` (SynapseML global aggregate), `297e3c9e4c` (quinn schema CSV).
     Is collecting caller-sized data in a library helper useful or noise?
   - TL002 `3e21e08d8e` and TL003 `dcc835238e`: right shape, intentional or small
     in context. Do tutorials or intentional exports count as useful?
   - Removed TL001 `7afbeaf794` (VACUUM), `e41b6f5609` and `6b6d7ebc9b` (DESCRIBE
     HISTORY): confirm that removing them was right.
2. **Bulk-label by `pattern`.** The 9 `sql-metadata`, 5 `sql-single-row` and 2
   `literal-dataframe` rows were all removed by the rule fixes. One decision per
   pattern confirms or reverts each change.

Filter the sheet on `status` and `pattern`, click `permalink`, and fill in `label`.
`corpus/out/findings-with-context.csv` has the same rows with snippets if you
have run `make benchmark` locally.

## Known gaps (likely false negatives)

Noted while reading the code. No new rules were added.

- **Attribute receivers (`self.df`).** koheesio's column-transformation base
  class runs `df = self.df; for ...: df = df.withColumn(...)`, a loop-carried
  `withColumn` used by every column transformation (TL003). The same happens in
  its Tableau Hyper writer (`_df.withColumn` over timestamp columns) and in
  `date_time` transformations. Its `PandasBuffer` writer calls
  `self.df.toPandas()` on whole DataFrames (TL001).
- **Helper and method return values.** koheesio
  `self.clean_dataframe().coalesce(1).write...parquet(...)` (TL002, probably
  intentional for Hyper, but review-worthy).
- **Dict or container receivers.** aws-glue-samples
  `raw["raw_skills"].select(...).collect()`, plus a joined, sorted `.collect()` of
  every skill version that then drives one fetch per row (TL001).
- **Implicit notebook `spark`.** Databricks and Synapse notebooks use a predefined
  `spark`. Re-running with `--assume-spark-session spark` adds 9 findings
  (azure-synapse-samples 6, including one TL004; azure-databricks-cookbook 2;
  SynapseML 1). These are unlabeled and not in the sheet.
- RDD `.collect()` (e.g. `df.rdd.map(...).collect()` in dataproc-templates) is out
  of scope for TL001 by design.

## Limitations

- One agent's suggestions; zero human reviewers. Labeling the emitted findings
  gives precision only. Recall would need an independent audit of the source
  (see the [protocol](../../benchmarks/real-world-protocol.md)).
- Tuned and evaluated on the same 12 repos. A held-out set split by project is
  needed before any precision claim.
- The corpus skews toward samples, books and libraries. Proprietary production
  pipelines may look different.
- Snippets and raw reports are not committed; licenses are permissive, but
  third-party code stays out of this repository. Permalinks point at the pinned
  commits.
