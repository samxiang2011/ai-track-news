# AI Track News Execution Repo

Runnable M1 pipeline for AI Track News:

```text
fetch -> normalize -> dedupe -> snapshot + manifest
```

This repo contains the execution layer only. Design decisions are maintained
upstream and are not mirrored here.

## Local environment

Local commands use this repository's ignored `.venv`. On this Mac:

```bash
/opt/homebrew/opt/python@3.13/bin/python3.13 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python --version
.venv/bin/python -m pip check
```

## Quick Start

Run a local dry run without network access:

```bash
.venv/bin/python -m pipeline.run_m1 --dry-run
```

Run a live M1 collection for include sources:

```bash
.venv/bin/python -m pipeline.run_m1
```

Report M1 health acceptance status from committed manifests:

```bash
.venv/bin/python -m pipeline.report_m1_health
```

Probe sources are excluded by default. Include them explicitly:

```bash
.venv/bin/python -m pipeline.run_m1 --include-probes
```

Dry-run outputs go under `data/dry-runs/` and are ignored by git. Live snapshots
and manifests are intended to be committed after review or by the future
workflow.

## GitHub Actions

`.github/workflows/m1-hourly.yml` runs the M1 collector every four hours (the file
name is historical) and can also be started manually. It writes an M1 health acceptance summary to the Actions run
and commits `data/snapshots/` and `data/manifests/` when those outputs change.
It no longer clusters, renders, or deploys the public Portal.

## Outputs

- `data/snapshots/YYYY-MM/<run_id>.jsonl`
- `data/manifests/YYYY-MM/<run_id>.json`

Each item follows the M1 schema: id, source id, canonical URL, title,
published/fetched timestamps, language, limited excerpt, topics, and reserved
cluster/origin fields.

## Source Health

The M1 gate is at least 80% healthy include sources over the validation window.
Probe sources are exploratory and excluded from the gate denominator.

The report shows both the gaps between observed runs and the gaps between
qualifying runs. It checks the most recent qualifying run's age even if the
next run has yet to arrive. A gap or age above 14 hours fails acceptance,
including during the initial 72-hour window. A recent failed health gate
also fails acceptance. A pass requires a full clean window. With no data,
the result is pending. The scheduled workflow reports warnings and keeps
publishing valid batches. To evaluate freshness during an outage, run the
report independently of the collector.

The collector accepts plain XML and bounded gzip responses for DeepMind.
The cs.AI feed uses arXiv's RSS host. Its category and item IDs are unchanged.
An empty successful response still contributes zero healthy sources.

HN LLM retries a 502 once. The workflow opts into `--hn-llm-upstream` to
query the same public title search directly via Algolia after two consecutive
502s. Only a validated first page is eligible for the usual normalization,
per-source limit and deduplication. The manifest keeps the RSS failure and
records the fallback separately, even when it recovers items. The CLI defaults
to no upstream query and dry runs never use it.
