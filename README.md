# Torchlight

[![CI](https://github.com/Kyle-j-bush/torchlight/actions/workflows/ci.yml/badge.svg)](https://github.com/Kyle-j-bush/torchlight/actions/workflows/ci.yml)
[![CodeQL](https://github.com/Kyle-j-bush/torchlight/actions/workflows/codeql.yml/badge.svg)](https://github.com/Kyle-j-bush/torchlight/actions/workflows/codeql.yml)
[![PyPI](https://img.shields.io/pypi/v/torchlight-spark)](https://pypi.org/project/torchlight-spark/)
[![Python](https://img.shields.io/pypi/pyversions/torchlight-spark)](https://pypi.org/project/torchlight-spark/)

Torchlight scans Python files and Jupyter notebooks for a few Spark DataFrame
patterns that are worth a second look in code review. It doesn't run your code,
import Spark, or send your source anywhere.

Needs Python 3.12+. No runtime dependencies.

## Install

```sh
pip install torchlight-spark
torchlight jobs/ notebooks/ path/to/file.py
```

The package is `torchlight-spark`. The command and import are `torchlight`. Don't
install it next to the unrelated `torchlight` package. `pipx install torchlight-spark`
also works.

## Rules

| Rule | Flags |
| --- | --- |
| TL001 | `.collect()` or `.toPandas()` on a Spark DataFrame with no recognized row limit |
| TL002 | `.coalesce(1)` feeding a DataFrame write |
| TL003 | `.withColumn()` assigned back to a DataFrame inside a loop |
| TL004 | `.repartition(1)` feeding a DataFrame write |
| TL005 | `list()` or `tuple()` over an unbounded `toLocalIterator()` |

A finding is a prompt to look, not a claim that the job will fail. `.distinct()`
on its own is never flagged. Torchlight also only reports on values it can trace
back to Spark. A variable named `df` isn't assumed to be one.

```python
from pyspark.sql import SparkSession

spark = SparkSession.builder.getOrCreate()
events = spark.read.parquet("events")
rows = events.collect()
```

```text
pipeline.py:5: TL001: Potential driver-memory risk from .collect()
```

The full message says where `events` came from, why driver memory matters, and
what to check. See the [rule catalog](docs/rules/README.md) for the rest.

## See a job as a picture

`torchlight map` draws what a file asks Spark to do, without running it:

```text
$ torchlight map etl.py
etl.py  2 inputs → 2 outputs · 3 shuffles · 3 runs · inputs read up to 3×
  Receipt: reads orders 3×, customers 3× · shuffles 5× (3 in the code) · 3 runs
  Tip: cache `enriched` after L7 (before count() at L8) — saves up to 4 reads (orders 2×, customers 2×) and 2 repeated shuffles.

  ●    orders = parquet s3://lake/orders · read 3×   L4
  │ ●  customers = table crm.customers · read 3×     L5
  ├─┘
  ⇄    enriched = join customers on customer_id      L6
  ○    enriched = filter status == paid              L7
  │    ↻ recomputed by each of 3 runs (not cached)
  ├─┐
  │ ▶  count()                                       L8
  ├─┐
  │ ⇄  daily = groupBy order_date → agg              L9
  │ ○  coalesce 1 · ⚠ one partition                  L10
  │ ■  csv s3://reports/daily (overwrite)            L10
  ⇄    orderBy desc(amount)                          L11
  ○    top = limit 100                               L11
  ▶    toPandas() → driver                           L12
```

`--format mermaid` and `--format markdown` print the same map as a Mermaid
diagram that GitHub draws in pull requests. See the [pipeline map guide](docs/map.md).

## Silencing a finding

Add a reason on the first or last line of the finding:

```python
rows = events.collect()  # torchlight: ignore[TL001] -- verified small lookup result
```

The reason is required. A bad rule ID or a missing reason is an error. Use
`--select TL001,TL002` or `--ignore TL003` to change which rules run.

## Configuration

Torchlight reads `[tool.torchlight]` from the nearest `pyproject.toml`:

```toml
[tool.torchlight]
select = ["TL001", "TL002", "TL003", "TL004", "TL005"]
ignore = []
exclude = ["generated/**", "vendor/**"]
# baseline = ".torchlight-baseline.json"
# assume-spark-session = ["spark"]
```

Databricks, Synapse/Fabric, AWS Glue and sparkmagic notebooks, and exported
Databricks `.py` notebooks, are detected from their metadata, and their predefined
`spark` is known automatically. Anywhere else a session is provided for you, pass
`--assume-spark-session spark`. See the [configuration reference](docs/configuration.md) and
[Databricks notes](docs/databricks.md).

## CI and pre-commit

```sh
torchlight --format github jobs/ notebooks/
torchlight --format json jobs/ > report.json
torchlight --format sarif jobs/ > torchlight.sarif
```

Exit code 0 means clean, 1 means findings, and 2 means scan errors only. Pre-commit:

```yaml
repos:
  - repo: https://github.com/Kyle-j-bush/torchlight
    rev: v0.8.0
    hooks:
      - id: torchlight
```

To adopt Torchlight on an existing codebase, record today's findings and fail
only on new ones:

```sh
torchlight . --write-baseline .torchlight-baseline.json
torchlight . --baseline .torchlight-baseline.json
```

To check only what a branch introduces (needs Git 2.45+ and full history):

```sh
torchlight . --changed-from origin/main
```

More in [CI integration](docs/integrations.md), [baselines](docs/baselines.md),
[Git comparison](docs/git-comparison.md), and [SARIF reporting](docs/reporting.md).

## Python API

```python
from pathlib import Path
from torchlight import Config, Scanner

config = Config.from_pyproject(Path("pyproject.toml"))
report = Scanner(config=config).scan([Path("jobs")])
print(report.render("json"))
```

See the [API reference](docs/python-api.md). The API is pre-1.0 and may change
between minor versions. Detector plugins are supported too; they run as ordinary
Python code, so only load ones you trust ([plugin docs](docs/plugins.md)).

## Limits

- Analysis is local to each file. It doesn't follow calls across functions or
  files, and it doesn't look inside SQL strings, RDDs, or DataFrames stored in
  lists or attributes.
- Notebook cells are read top to bottom, not in execution order. Unrecognized
  magics make Torchlight forget what it knew before them.
- A clean scan means none of the supported patterns were found. It doesn't mean
  the job is safe or fast.

The [test corpus](benchmarks/README.md) is 73 synthetic cases. A
[real-world corpus run](docs/benchmarks/real-world-corpus.md) over 12 public Spark
projects found 25 findings in about 112k lines, 3 of them useful before the TL001
fixes and 3 of 9 after (12% and 33%). Those labels come from two AI reviews, not
a human, and the rules were tuned on the same projects. On 8
[held-out projects](docs/benchmarks/held-out-corpus.md) measured once with frozen
rules, 20 of 80 findings were useful (25%): TL003 19 of 24, TL001 0 of 52. See
[analysis boundaries](docs/analysis.md) for the details.

## More

[Docs index](docs/README.md) · [Changelog](CHANGELOG.md) · [Roadmap](docs/development/roadmap.md) ·
[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

## License

Apache-2.0. Copyright 2026 Kyle Bush. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
