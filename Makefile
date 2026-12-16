# Development shortcuts. Torchlight itself needs no build step or dependencies.
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

.PHONY: benchmark test

# Fetch the pinned real-world corpus (network, first run only), scan it, and
# rewrite corpus/findings.csv and corpus/results.json. See
# docs/benchmarks/real-world-corpus.md. Corpus code is never executed.
benchmark:
	$(PYTHON) -m scripts.fetch_corpus
	$(PYTHON) -m scripts.run_corpus

test:
	$(PYTHON) -m unittest discover -s tests
	$(PYTHON) -m scripts.check_benchmark
