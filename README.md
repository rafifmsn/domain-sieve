<p align="center">
  <img src="./domain-sieve-thumb.jpg" alt="Domain Sieve" width="100%" />
</p>

<p align="center">
  <a href="https://www.python.org/downloads/release/python-3120/">
    <img src="https://img.shields.io/badge/python-3.12-blue" alt="Python 3.12" />
  </a>
  <a href="https://pytorch.org/">
    <img src="https://img.shields.io/badge/pytorch-CUDA%20FP16-ee4c2c" alt="PyTorch CUDA" />
  </a>
  <a href="https://github.com/unclecode/crawl4ai">
    <img src="https://img.shields.io/badge/renderer-crawl4ai-0b6e65" alt="Crawl4AI" />
  </a>
  <a href="./LICENSE">
    <img src="https://img.shields.io/badge/license-MIT-slate" alt="License MIT" />
  </a>
</p>

<p align="center">
  A single-node, language-agnostic pipeline for discovering, rendering, and classifying web-abuse domains. It ingests Static/Tiled and RFC 6962 Certificate Transparency (CT) logs, filters candidates through TOML profiles and PaaS-exempt Tranco tiers, renders live hosts in an asset-aborted Chromium pool (<code>crawl4ai</code>) with per-IP concurrency caps, classifies pages across <code>gambling</code>, <code>predatory_loans</code>, <code>phishing_scam</code>, <code>explicit_adult</code>, and <code>other_illegal</code> via FP16 zero-shot NLI (<code>MoritzLaurer/bge-m3-zeroshot-v2.0</code>), and emits structured SQLite, JSONL, CSV, and batch outputs.
</p>

<p align="center">
  <a href="#motivation">Motivation</a> &middot;
  <a href="#architecture-overview">Architecture Overview</a> &middot;
  <a href="#quickstart">Quickstart</a> &middot;
  <a href="#development--commands">Development &amp; Commands</a>
</p>

## Motivation

Server-scale OSINT and threat platforms evaluated in [repo-analysis.html](repo-analysis.html) rely on heavy multi-container stacks (Elasticsearch, Neo4j, Redis, RabbitMQ, MinIO) that overtax single-machine memory while missing modern Static/Tiled CT logs and deterministic URL canonicalization.
`domain-sieve` replaces distributed broker overhead and brittle raw-HTTP pre-fetches with one self-contained Python pipeline optimized for zero-network triage, continuous browser concurrency, and verifiable per-run telemetry.

## Architecture Overview

```mermaid
flowchart LR
    D["1. Discovery (Tiled & Classic CT, NRD, SAN Clusters)"] --> G["2. Profile Gate & Tiered Tranco (O(1) Set)"]
    G --> P["3. DNS/TCP Gate & Crawl4AI (14 Tabs, Per-IP Cap)"]
    P --> M["4. Multilingual NLI (FP16) & Sharded JSON"]
    M --> E["5. JSONL / CSV / Batch Export"]
```

![Evaluation and Throughput Summary](docs/assets/eval_benchmark.png)

Throughput and footprint were measured on a single CUDA-enabled machine (15 GiB RAM, 6 GB VRAM RTX 3050, 12-thread AMD Ryzen 5 6600H).
Details on module boundaries, TOML profiles, and architectural trade-offs live in [docs/architecture.md](docs/architecture.md) and [docs/decisions.md](docs/decisions.md).

## Quickstart

```sh
uv sync
uv run playwright install chromium
cp .env.example .env

# Run live Static/Tiled + RFC 6962 CT discovery, crawling, GPU classification, and Rich UI
uv run python -m sieve.run

# Export high-confidence hits into URL batches, candidates.csv, and hits.jsonl
uv run python -m sieve.export
```

## Development & Commands

| Task | Command | Notes |
| :--- | :--- | :--- |
| Install | `uv sync && uv run playwright install chromium` | Installs Python dependencies, CUDA PyTorch, and headless Chromium |
| Run Pipeline | `uv run python -m sieve.run` | Polls Tiled and RFC 6962 CT logs (`--profile`, `--tranco-file`, `--doh`, `--dnstwist`, `--seed-file`, `--nrd-file`, `--no-ui`) |
| Test Suite | `.venv/bin/pytest tests/ -v` | Runs unit and integration tests covering profiles, Tiled CT, Tiered Tranco, SAN clusters, per-IP caps, and runner |
| Classifier Eval | `uv run python -m sieve.eval --backends nli` | Benchmarks NLI (and optional `jev`) on the 120-sample multilingual `data/eval/benchmark_set.jsonl` with per-category and per-language F1 |
| Batch Export | `uv run python -m sieve.export --min-confidence 0.70` | Writes URL `batch_*.txt` files, `candidates.csv`, and `hits.jsonl` under `data/exports/<YYYY-MM-DD>/` |
| CSV Enrichment | `uv run python -m sieve.enrich --input data/exports/<YYYY-MM-DD>/candidates.csv` | Appends concise `note` summaries and `mechanism_tag` using any OpenAI-compatible `ENRICH_BASE_URL` |
