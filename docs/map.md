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

## The receipt

Under the headline, the receipt tallies what the code will ask Spark to do, then
gives one tip when caching would help.

- **reads** is how many times each input is read, counting every run that redoes it.
- **shuffles** is how many times shuffle steps run, repeats included. The headline
  counts shuffle steps written in the code; the receipt adds "(N in the code)" when
  repeats make the two differ.
- **Tip** names the DataFrame to `cache()`, and where: after its line, before the
  first run that needs it.

The tip is found by simulation, not by rule of thumb. Torchlight tries caching each
DataFrame that two or more runs redo, counts again, and keeps the one that saves the
most input reads. Ties go to the most shuffles saved, then to the step nearest the
runs. If no cache would save a read, there is no tip. A `cache()` placed after the
first run only helps later runs, so the tip only ever points before the first run
that needs it.

Every number is an upper bound ("up to"): Spark can reuse work the source order
does not show, such as shuffle files or its own caches, and Torchlight counts what
the code says, not what Spark will do. Runs inside a loop are counted once, since
the map cannot know how many times the loop turns, so a flow with a loop run in
its path gets no tip.

The receipt appears in `text` and `markdown` output. The Mermaid title is
unchanged. Nothing in the receipt runs Spark or reads your data.

## Compare a change

```sh
torchlight map --changed-from origin/main job.py
torchlight map --changed-from origin/main --format markdown jobs/
```

```text
job.py  inputs 1 → 2 · shuffles 0 → 1 · runs 2 → 3 · inputs read up to 2× → 3×
  + input: refunds = table crm.refunds at L4
  + shuffle: groupBy day → count at L5
  + run: show() at L5
```

Only changed files are mapped. The [Git comparison](git-comparison.md) compares
the merge base of `origin/main` and `HEAD` with your working tree, including
local edits. It needs Git 2.45+ and full history.

`+` shows additions at current lines, `-` removals at old lines. New files are
all `+`, deleted files all `-`. Mermaid and Markdown show both on one diagram
per file, with additions in green and removals dashed in red.

Moving lines or inserting notebook cells doesn't change a step. Torchlight
matches each step by kind, label, DataFrame name and scope. It uses upstream
steps to tell repeated calls apart, so inserting a filter doesn't mark every
step below it as new. Cache changes appear on their own lines.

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

- `json`: one JSON document for all files, for coding agents (see below).

Directories are searched like `torchlight` scans them, honoring configured
excludes and `assume-spark-session`. Files without any Spark DataFrame flow are
skipped; a file named on the command line says so.

Exit codes: 0 when every input was read, 2 when any file could not be read or
parsed (the others are still mapped).

## For coding agents

`torchlight map --format json FILE...` prints one short JSON document an agent
can read before and after an edit, to see whether it added a shuffle or made an
input get read more times. It is stable (`schema_version: 1`) and sorted, and
`line` is where to look. For the example above (trimmed):

```json
{
  "schema_version": 1,
  "files": [
    {
      "path": "etl.py",
      "headline": "2 inputs -> 2 outputs - 3 shuffles - 3 runs - inputs read up to 3x",
      "counts": {"inputs": 2, "outputs": 2, "shuffles": 3, "runs": 3,
                 "loop_runs": 0, "unknown": 0, "max_reads": 3},
      "inputs": [{"label": "parquet s3://lake/orders", "line": 4,
                  "name": "orders", "cell": null, "reads": 3}],
      "shuffles": [{"label": "join customers on customer_id", "line": 6}],
      "runs": [{"label": "count()", "line": 8, "in_loop": false}],
      "outputs": [{"label": "csv s3://reports/daily (overwrite)", "line": 10}],
      "unknowns": [],
      "recomputed": [{"name": "enriched", "line": 7, "runs": 3}]
    }
  ],
  "errors": []
}
```

- `counts` are the headline numbers. `runs` includes writes; `loop_runs` are the
  runs inside a loop.
- `recomputed` lists uncached DataFrames that several runs redo.
- `cell` is the notebook cell number, or `null` in a `.py` file.
- A file with no Spark flow is left out, unless you named it: then it is listed
  with zero counts and empty lists.
- Errors are in `errors` and on stderr, and the exit code is 2.

To use it, paste this into `AGENTS.md` or `CLAUDE.md`:

```markdown
Before and after editing Spark code, run `torchlight map --format json <changed files>`.
Compare `counts.shuffles`, `counts.max_reads` and `counts.runs` (and `recomputed`).
If any went up, or `unknown` did, say why in your summary or undo the change.
Use each entry's `line` to find the step.
```

## PR blast radius

```sh
torchlight map --blast-radius origin/main jobs/
torchlight map --blast-radius origin/main --format markdown jobs/
```

See which Spark steps a change touches and which outputs and runs use them.
Markdown lists the affected outputs and highlights touched steps and their
downstream paths in a Mermaid diagram, ready to paste into a PR comment.

Like [`--changed-from`](git-comparison.md), this needs Git 2.45+ and compares
the working tree (including staged and non-ignored untracked files) to the
merge base of `REF` and `HEAD`. It does not fetch or change the checkout.
Configured excludes still apply.

Python steps are touched when their source lines overlap a changed line.
A deletion with no replacement marks the next surviving line, or the last line
if the deletion was at the end of the file.
Any change to an `.ipynb` touches all its Spark steps, including metadata-only
changes. Deleted files and files with no touched Spark flow are omitted.
The command exits 0 even when outputs are affected, or 2 on errors.

## Post the map on pull requests

Copy the [pinned workflow](../.github/examples/torchlight-map-comment.yml) into
`.github/workflows/`. On each pull request it maps the changed `.py` and `.ipynb`
files and keeps **one** comment up to date with each file's headline and diagram.
It needs a Torchlight release that includes `torchlight map`; set the pinned
version in the file to that release.

- **Changed files** come from `git diff` against the pull request's base commit.
  Deleted files are skipped, and names with spaces are handled.
- **One comment.** It is found by a hidden `<!-- torchlight-map -->` marker, and
  only a comment written by `github-actions[bot]` counts. It is edited in place,
  or created the first time.
- **No Spark flow in the change.** If a map comment already exists, it is edited
  to say so, so a stale map is never left behind. If there is none, nothing is
  posted.
- **Long output.** Comments are limited to 65,536 characters. The workflow adds
  whole files until the limit, then says how many were left out and links to the
  job summary. The job summary (`$GITHUB_STEP_SUMMARY`) always has the full map.
- **Failures.** The map never fails the build. The job fails only on a real tool
  error (exit 2, for example a file that cannot be parsed); the comment is still
  posted first.

Security:

- Torchlight is installed from PyPI at a pinned version, never from the pull
  request's code, and it only reads files.
- The workflow uses `pull_request` with `contents: read` and
  `pull-requests: write`. Do not change it to `pull_request_target` while checking
  out the pull request's code: that gives untrusted code a write token.
- On pull requests from forks, and from Dependabot, GitHub makes the
  `pull_request` token read-only, so a comment cannot be written. The workflow
  skips the comment step there and the map appears only in the job summary. To
  comment on forks you need two workflows (one builds the map, a `workflow_run`
  one posts it). That is more to get right, so this example does not do it.

Other views of a change, such as a map diff or blast radius, are being built
separately and can be added to this same comment.

## Limits

The map follows the same values as the linter, so the
[analysis boundaries](analysis.md) apply: one file at a time, no following into
helper functions, and no guessing about unfamiliar APIs. Each function is drawn
separately. On the 8-project held-out corpus, 118 of 196 mapped files (60%) had
no `?` box and 133 (68%) had `?` for at most a fifth of their steps.

To map a directory literally named `map`, write `./map`.
