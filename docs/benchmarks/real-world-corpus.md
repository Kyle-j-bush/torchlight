# Real-world PySpark corpus: first run

**2026-12-14. Status: AGENT-LABELED, NOT HUMAN-REVIEWED.** The `label` column of
[`corpus/findings.csv`](../../corpus/findings.csv) was filled by AI agents at the
maintainer's request, not by a person reading each finding. Two models reviewed
every row: Claude (which also wrote the rule changes) and GPT-6.3 Astra (a
[second review](https://github.com/Kyle-j-bush/torchlight/pull/27#issuecomment-7720635658)
that saw the first one's suggestions, so it is not independent). Where they
disagreed, the [labeling policy](#labeling-policy) below decided. The rules were
tuned on this same corpus, so post-fix numbers are optimistic. For a number
not tuned on the same code, see the [held-out corpus](held-out-corpus.md)
(25% overall; TL003 79%, TL001 0%).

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
- No `--assume-spark-session`. Until the [platform `spark`
  change](#follow-up-platform-spark-in-notebooks), the `spark` that Databricks and
  Synapse notebooks provide was unknown.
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
(high/medium/low) and `suggested_reason` from the first pass. `label` and `note`
hold the final labels (see the status note at the top); each `note` starts with
`agent (Claude+Astra), delegated by maintainer:` so they can't be mistaken for a
human review. `run_corpus` keeps them across re-runs (keyed by `id`).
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

| Rule | v0.8.0 | After parse fixes | After rule fixes | Useful (v0.8.0) | Useful (after) |
| --- | ---: | ---: | ---: | ---: | ---: |
| TL001 driver collect / toPandas | 22 | 22 | **6** | 1 / 22 | 1 / 6 |
| TL002 coalesce(1) write | 1 | 1 | 1 | 0 / 1 | 0 / 1 |
| TL003 loop-carried withColumn | 2 | 2 | 2 | 2 / 2 | 2 / 2 |
| TL004 repartition(1) write | 0 | 0 | 0 | not estimable | not estimable |
| TL005 list(toLocalIterator()) | 0 | 0 | 0 | not estimable | not estimable |
| **Total** | **25** | **25** | **9** | **3 / 25** | **3 / 9** |

Labels over all 25 findings: 3 useful, 13 noise, 9 wrong. Of the 9 still
reported: 3 useful, 5 noise, 1 wrong. Of the 16 removed: 0 useful, 7 noise,
9 wrong.

**Precision (agent-labeled, not human-reviewed):** 3/25 = **12%** for v0.8.0, and
3/9 = **33%** after the rule fixes. That second number is tuned on the same data,
so treat it as an upper bound. Non-useful findings per KLOC fell from 0.20 to
0.05. The headline is low volume, not high precision: 25 findings in 112k lines,
and TL001 was almost entirely noise. Per-rule samples are tiny (TL002 and TL003
have 1 and 2 findings), so per-rule precision says little.

### Noisiest patterns (v0.8.0)

| # | Pattern | Findings | Labels | Changed? |
| --- | --- | ---: | --- | --- |
| 1 | `spark.sql("SHOW / DESCRIBE / VACUUM ...").collect()` | 9 | noise (7), wrong (2) | Yes, removed |
| 2 | `spark.sql("SELECT COUNT(*) ..." or "... LIMIT 1").collect()` | 5 | wrong | Yes, removed |
| 3 | `createDataFrame([...literal rows...]).collect()` | 2 | wrong | Yes, removed |
| 4 | Library code collecting distinct keys or IDs to drive Python | 2 | useful (1), noise (1) | No: size depends on caller data |
| 5 | `toPandas()` in a conversion or plotting helper | 2 | noise | No |
| 6 | `select(*aggregates).collect()` built by a helper; small config-file read | 2 | wrong (1), noise (1) | No: not statically provable |

Patterns 4–6 stay as warnings on purpose. Whether they are small depends on data
the analyzer cannot see, and suppressing them would mean guessing. Pattern 4
contains the corpus's one useful TL001 finding (quinn `flatten_map`), which is
why it can't be suppressed as a whole. The one `wrong` in pattern 6 (SynapseML
scalers, `cdb1f1b7dc`) is a real false positive: every subclass passes only global
aggregates, but proving that needs cross-class analysis Torchlight doesn't do.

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
`status=removed`, and **none of them is labeled useful**. The second review
re-checked each one at the pinned commit; for example, a non-dry-run `VACUUM`
returns a single path. The two `DESCRIBE HISTORY` rows are small here because the
tables are fresh demo and test tables; history size in general grows with commits.
The 71 synthetic regression cases and the unit tests pass.

## Follow-up: platform `spark` in notebooks

Torchlight now treats `spark` as a SparkSession in notebooks whose metadata
shows a platform that creates one (Databricks, Synapse/Fabric, AWS Glue
interactive sessions, sparkmagic PySpark) and in Databricks `.py` exports. On
this corpus that adds **10 findings** (9 TL001, 1 TL003). Both reviews confirmed
that every one is on a real platform session and a real Spark DataFrame, so
detection was right each time. Only one is useful: a Synapse tutorial that casts
all ~96 columns of a CSV with `withColumn` in a loop (TL003).

The other 9 are TL001 in tutorials on small data: plotting conversions of a
~100 KB panel or a table capped at 10,000 rows by an earlier chapter,
`groupBy(<few categories>).count()`, and a data-quality rules table. The same
code with an explicit `SparkSession.builder.getOrCreate()` was already flagged;
the noise is TL001 not knowing data size, not the platform detection.

| | Before | After platform `spark` |
| --- | ---: | ---: |
| Findings | 9 | 19 |
| Useful | 3 | 4 |
| Precision | 33% | 21% |

Recall goes up and precision goes down. Whether that trade is worth it is a
product decision, recorded in the pull request.

## Labeling policy

Two judgment calls decided every disagreement between the reviews:

- **Library helpers whose result size depends on the caller.** `useful` when the
  collected set can grow with the number of data rows and the code then builds
  something per item (quinn `flatten_map` collects every distinct map key, then
  adds one column per key). `noise` when the helper's whole purpose is the
  conversion (a public `toPandas` wrapper: the size decision belongs to the
  caller) or when size tracks schema width, tenants in an opt-in mode, or
  benchmark trials rather than rows.
- **Deliberate single-file exports in examples.** `noise`. The cookbook notebook
  writes a 3.4 MB CSV several ways to compare the output, and `coalesce(1)` is the
  lesson. Torchlight can't see intent, so TL002 will keep firing on such code;
  that is acceptable, but it isn't useful here.

The rows where the final label differs from the first-pass suggestion:

| ID | Suggested | Final | Reason |
| --- | --- | --- | --- |
| `ab9333aa9e` | noise | useful | Distinct map keys are unbounded and drive a per-key projection |
| `3e21e08d8e` | useful | noise | Intentional single-file export of a small tutorial file |
| `b019581548` | noise | wrong | `DESCRIBE` of a one-column test fixture returns one field row |
| `6c59490ccd` | useful | noise | An earlier chapter writes the plotted table with `limit(10000)` |

To replace these with a human review, overwrite `label` and `note` in
[`corpus/findings.csv`](../../corpus/findings.csv) and update this report.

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
- **Implicit notebook `spark`.** Fixed for notebooks with platform metadata (see
  [above](#follow-up-platform-spark-in-notebooks)). Notebooks without it, such as
  Synapse notebooks saved with a plain `python3` kernel, still need
  `--assume-spark-session`; doing that for every file adds findings that are not
  in the sheet.
- RDD `.collect()` (e.g. `df.rdd.map(...).collect()` in dataproc-templates) is out
  of scope for TL001 by design.

## Limitations

- Two agents' labels, the second not blind to the first; zero human reviewers. Labeling the emitted findings
  gives precision only. Recall would need an independent audit of the source
  (see the [protocol](../../benchmarks/real-world-protocol.md)).
- Tuned and evaluated on the same 12 repos. The [held-out
  corpus](held-out-corpus.md) is the precision figure to quote.
- The corpus skews toward samples, books and libraries. Proprietary production
  pipelines may look different.
- Snippets and raw reports are not committed; licenses are permissive, but
  third-party code stays out of this repository. Permalinks point at the pinned
  commits.
