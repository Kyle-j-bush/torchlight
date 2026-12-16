# Held-out PySpark corpus: first measurement

**2026-12-15. Status: AGENT-LABELED, NOT HUMAN-REVIEWED.** Two AI reviewers labeled
every finding independently and without seeing each other's labels: reviewer A
(a Claude subagent) and reviewer B (GPT-6.3 Astra). The maintainer delegated the
labeling. Disagreements were resolved by the
[labeling policy](real-world-corpus.md#labeling-policy) by the agent that ran the
benchmark, which is also a Claude model. Both reviewers' raw numbers are reported
next to the reconciled ones.

This is the first precision figure for Torchlight that was not tuned on the same
code. The repos were chosen and pinned before any Torchlight run, and the rules
were frozen first (v0.8.0 plus the SQL/literal TL001 bounds, `Optional`/return-type
annotations, and the platform notebook `spark`). Nothing here was used to change
a rule. If a rule is ever changed because of these results, this set stops being
held-out and a new one is needed.

## Corpus

Eight permissively licensed repos (`corpus/heldout.yaml`). None shares a repo,
fork, org or book series with the 12-repo [development corpus](real-world-corpus.md),
and `scripts/fetch_corpus.py` refuses duplicate names or URLs across manifests.

| Repo | Kind | License | Files | Notebooks | PySpark lines |
| --- | --- | --- | ---: | ---: | ---: |
| [adidas/lakehouse-engine](https://github.com/adidas/lakehouse-engine) | production ETL framework | Apache-2.0 | 269 | 0 | 27,002 |
| [quintoandar/butterfree](https://github.com/quintoandar/butterfree) | feature-store ETL library | Apache-2.0 | 234 | 5 | 13,049 |
| [capitalone/datacompy](https://github.com/capitalone/datacompy) | DataFrame comparison library | Apache-2.0 | 62 | 0 | 11,318 |
| [yahoo/TensorFlowOnSpark](https://github.com/yahoo/TensorFlowOnSpark) | distributed ML library | Apache-2.0 | 44 | 0 | 3,354 |
| [tirthajyoti/Spark-with-Python](https://github.com/tirthajyoti/Spark-with-Python) | Jupyter notebooks | MIT | 45 | 44 | 1,296 |
| [MingChen0919/learning-apache-spark](https://github.com/MingChen0919/learning-apache-spark) | Jupyter notebooks, ML | MIT | 55 | 53 | 2,462 |
| [microsoft/Azure-Databricks-NYC-Taxi-Workshop](https://github.com/microsoft/Azure-Databricks-NYC-Taxi-Workshop) | Databricks `.py` exports | MIT | 52 | 0 | 5,359 |
| [LearningJournal/Spark-Streaming-In-Python](https://github.com/LearningJournal/Spark-Streaming-In-Python) | Structured Streaming jobs | MIT | 45 | 0 | 1,022 |
| **Total** | | | **806** | **102** | **64,862** |

## Method

```sh
python -m scripts.fetch_corpus --manifest corpus/heldout.yaml
python -m scripts.run_corpus --manifest corpus/heldout.yaml
```

The run is the same as for the development corpus. Outputs go to
`corpus/heldout-findings.csv` and `corpus/heldout-results.json`; snippets go to
the gitignored `corpus/out/heldout/`. Both reviewers got the same brief (label
definitions, the labeling policy, read-only access to the pinned checkouts) and
labeled all 80 rows. Each row's `note` records the reason. Where the reviewers
split, the note says `[reviewers split: A=... B=...]`.

## Results

No crashes or timeouts. There were 4 scan errors, all from genuinely invalid
source: a bare `pip install` line in a plain `.py` file, Scala syntax in two
Python cells, and an unfinished exercise line. None came from a Torchlight bug.

**Agreement:** the reviewers agreed on 68 of 80 labels (Cohen's κ = 0.71). All
12 disagreements were useful vs noise.

| | Findings | Useful (reconciled) | Reviewer A | Reviewer B |
| --- | ---: | ---: | ---: | ---: |
| TL001 collect / toPandas | 52 | **0** (0%) | 0 | 7 |
| TL002 coalesce(1) write | 4 | **1** (25%) | 1 | 2 |
| TL003 loop-carried withColumn | 24 | **19** (79%) | 20 | 22 |
| TL004, TL005 | 0 | – | – | – |
| **Total** | **80** | **20 (25%)** | 21 (26%) | 31 (39%) |

Four TL001 findings are `wrong`: global aggregates (`mean(...)`,
`groupBy().sum()`) that always return one row. Everything else is `noise`.

### By where the DataFrame evidence came from

| Evidence | Findings | Useful (reconciled) |
| --- | ---: | ---: |
| `Optional[DataFrame]` / `DataFrame \| None` parameter (new) | 41 | 19 |
| Platform notebook `spark` (new) | 5 | 1 |
| `-> DataFrame` return annotation (new) | 1 | 0 |
| Everything Torchlight already tracked | 33 | 0 |

The `Optional` annotation support added nothing on the development corpus, but
on this set it is the source of 19 of the 20 useful findings. lakehouse-engine
and butterfree annotate transformer parameters as `Optional[DataFrame]`, and
their column loops are TL003's best real-world hits.

## What this says

- **TL003 is worth having.** 19 of 24 findings are production transformers
  looping `withColumn` over caller-supplied columns, `df.columns` or schema fields.
  The rest are tiny loops, test helpers, or `explode` loops where the suggested
  `withColumns` fix can't apply.
- **TL001, as it stands, is mostly noise on real code.** 0 of 52 useful here
  (reviewer B: 7), and 1 of 15 still reported on the development corpus. Its
  findings are small example tables, test assertions, config lookups and one-row
  aggregates. Most of that is information Torchlight can't see: data size lives in
  files, tables and callers. This is the biggest open question for the rule set.
- **The platform `spark` change** found 1 useful of 5 here, about the same as on
  the development corpus (1 of 10).
- 25% overall is low. Nearly all of the cost is TL001.

Observations for future *development* work (not acted on, to keep this set
held-out): TL003 on `withColumn(..., explode(...))` loops can't use the
`withColumns` fix; two of the TL001 `wrong` rows are global aggregates written as
`select(mean(...))` and `groupBy().sum()`.

## Limitations

- No human labels. The reconciler is the same model family as reviewer A and
  sided with A on 11 of the 12 splits; reviewer B's numbers are the upper end.
- 80 findings, dominated by two repos (butterfree 41, lakehouse-engine 28).
  Per-rule numbers for TL002 (4 findings) mean little; TL004 and TL005 never fired.
- Precision only. Recall needs an independent audit of the source (see the
  [protocol](../../benchmarks/real-world-protocol.md)).
