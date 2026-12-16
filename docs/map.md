# Pipeline map

`torchlight map` draws what a PySpark file asks Spark to do: where data is read,
joined, shuffled between machines, and written, and which lines make Spark run.
Like the rest of Torchlight, it reads the code only. It never imports Spark or
runs the file, and it needs no cluster.

The map describes code; it does not report findings and never fails a build.

```sh
torchlight map jobs/etl.py
torchlight map --format mermaid jobs/etl.py   # one diagram, renders on GitHub
torchlight map --format markdown jobs/        # headline + Mermaid per file
```

## Example

```python
from pyspark.sql import SparkSession, DataFrame
from pyspark.sql import functions as F

spark = SparkSession.builder.getOrCreate()
orders = spark.read.parquet("s3://lake/orders")
customers = spark.table("crm.customers")
enriched = orders.join(customers, "customer_id")
enriched = enriched.filter(F.col("status") == "paid")
print(enriched.count())
daily = enriched.groupBy("order_date").agg(F.sum("amount").alias("revenue"))
daily.coalesce(1).write.mode("overwrite").csv("s3://reports/daily")
top = enriched.orderBy(F.desc("amount")).limit(100)
top.toPandas().to_csv("top.csv")
```

```text
etl.py  2 inputs → 2 outputs · 3 shuffles · 3 runs · inputs read up to 3×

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

  ● read   ○ step   ⇄ shuffle (rows move between machines)   ▶ Spark runs   ■ write
  Each ▶ redoes the steps above it that are not cached, so orders is read up to 3 times.
```

Read it top to bottom. Each line going down carries a DataFrame to the steps that
use it. The last step to use a DataFrame continues straight down; earlier ones
branch to the right.

| Mark | Meaning |
| --- | --- |
| `●` | A read: a file, table, SQL query, `range()` or `createDataFrame()`. |
| `○` | A step that stays on each machine, such as `filter` or `select`. Straight runs of these share one row. |
| `⇄` | A shuffle: a join, grouping, sort, `distinct` or repartition, where rows can move between machines. |
| `▶` | Spark runs here: `count()`, `show()`, `collect()`, `toPandas()`, `display()`. |
| `■` | A write, or a temporary view. |
| `◌` | A DataFrame handed in: a function parameter, or the result of a function annotated `-> DataFrame`. |
| `?` | Code Torchlight does not follow, such as a helper from another module. The map stops there rather than guessing. |
| `◇` | A DataFrame that depends on which branch of an `if` ran. |

## The headline

- **Inputs and outputs** count reads, and writes plus views plus results brought
  back to Python with `collect()`, `toPandas()` or `toLocalIterator()`.
- **Shuffles** count the steps that can move rows between machines. Spark can
  skip some, for example with a broadcast join, so read it as "up to".
- **Runs** count the lines that make Spark do work. Runs inside a loop are
  marked, since they can happen many times.
- **Inputs read up to N×**: Spark redoes every step above a run unless a
  DataFrame was cached before that run. Torchlight follows `cache()`,
  `persist()` and `checkpoint()` in source order, so caching after the first run
  only helps later runs. It is an upper bound: Spark can sometimes reuse work.
- **Unknowns** count `?` boxes.

## Formats

- `text` (default): the terminal drawing. Color is on when writing to a terminal
  and `NO_COLOR` is unset; use `--color always|never` to choose. Use `--ascii` for
  terminals without box-drawing characters (chosen automatically when the output
  encoding can't print them).
- `mermaid`: one Mermaid flowchart with the headline as its title. GitHub,
  GitLab and many editors draw Mermaid in Markdown.
- `markdown`: for each file, its name, the headline, and a fenced Mermaid block.
  Paste it into a pull request comment or append it to a GitHub Actions job
  summary:

  ```sh
  torchlight map --format markdown jobs/ >> "$GITHUB_STEP_SUMMARY"
  ```

Directories are searched like `torchlight` scans them, honoring configured
excludes and `assume-spark-session`. Files without any Spark DataFrame flow are
skipped; a file named on the command line says so.

Exit codes: 0 when every input was read, 2 when any file could not be read or
parsed (the others are still mapped).

## Limits

The map follows the same values as the linter, so the
[analysis boundaries](analysis.md) apply: one file at a time, no following into
helper functions, and no guessing about unfamiliar APIs. Each function is drawn
separately. On the 8-project held-out corpus, 118 of 196 mapped files (60%) had
no `?` box and 133 (68%) had `?` for at most a fifth of their steps.

To map a directory literally named `map`, write `./map`.
