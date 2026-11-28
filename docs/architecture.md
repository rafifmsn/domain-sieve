# Architecture Overview

`domain-sieve` is a single-node asynchronous pipeline designed for continuous or bounded collection sessions on a dedicated workstation or server without container orchestration or external message brokers.

## End-to-End Sequence

```mermaid
sequenceDiagram
    autonumber
    participant D as Discovery (discover.py)
    participant G as Profile Gate & Tranco (profile.py / discover.py)
    participant S as Store & Canon (store.py / canon.py)
    participant P as DNS/TCP Gate (crawler.py)
    participant C as CrawlPool (crawler.py)
    participant M as Classifier (classify.py)
    participant F as Metrics & Shards (metrics.py)
    participant E as Exporter & Enricher (export.py / enrich.py)

    D->>G: Host groups from Tiled CT, RFC 6962 CT, CertStream, NRD/seeds, ring links
    G->>S: Lexical/infra filter + Tiered Tranco (10k-50k drop, PaaS-exempt, 50k-1M demote)
    S->>S: validate_and_canonicalize + O(1) seen_keys + INSERT OR IGNORE
    S->>P: claim_queued_batch (priority ASC, discovered_at DESC)
    P->>P: Concurrent system/DoH DNS + profile sinkhole check + parallel TCP 443/80 probe
    P->>C: LiveTarget(record, ip) buffered into live_queue
    C->>C: 14 crawl_one workers + IpConcurrencyLimiter (<=2/IP) + 70% RAM gate
    C->>M: Pruned Markdown (title, meta, headings, body excerpt)
    M->>M: Micro-batched NliClassifier (CUDA FP16) or JevClassifier
    M->>F: Write sharded JSON artifact, update metrics.jsonl & Rich dashboard
    M->>D: Outbound ring links + bounded SAN cluster siblings (confidence >= 0.70)
    S->>E: Export classified hits into batch_*.txt, candidates.csv & hits.jsonl
```

## TOML Profiles & Language Agnosticism

`sieve/profile.py` loads immutable `SieveProfile` definitions from `profiles/*.toml` via stdlib `tomllib` with single-level `extends` inheritance.
`profiles/default.toml` defines the language-agnostic taxonomy (`gambling`, `predatory_loans`, `phishing_scam`, `explicit_adult`, `other_illegal`, `benign`), category aliases for legacy database migration, English cross-lingual NLI hypotheses, multilingual `suspect_tokens`, `infra_subdomains`, `paas_exempt_roots`, and multilingual registrar `parked_markers`.
Regional overlays such as `profiles/id.toml` (`--profile id` or `SIEVE_PROFILE=id`) append local `sinkhole_ips`, `blockpage_hosts`, `blockpage_text_markers`, `target_patterns`, and `text_normalizers` without hardcoding country-specific constants in Python modules.

## Canonicalization & Persistence

`validate_and_canonicalize` in `sieve/canon.py` enforces strict URL constraints (`http`/`https`, configurable `max_length` defaulting to `2048`, no embedded credentials, no ports, no raw IPs, no `localhost`) and generates `canonical_key` (strip scheme, strip leading `www.` only, lowercase hostname, strip query and fragment, strip trailing `/`, preserve case-sensitive path) plus `canonical_hash` (`SHA-256`).

`SieveStore` in `sieve/store.py` manages a SQLite WAL database (`data/sieve.db`) with four tables (`urls`, `runs`, `eval_runs`, `source_cursors`) and automatic in-place schema migration for legacy column names and category aliases.
On startup, `SieveStore` preloads all `canonical_key` values into an in-memory `seen_keys` set so `enqueue_many` rejects cross-source duplicates in `O(1)` time before touching SQLite.
`claim_queued_batch` orders queued rows by `priority ASC, discovered_at DESC`, placing `seed`, `ring`, `san_cluster`, and `dnstwist` (`0`) ahead of normal CT/NRD hits (`1`) and Tranco `50k-1M` demoted domains (`2`).

## Discovery, Tiered Tranco & Backpressure

`sieve/discover.py` combines Static/Tiled CT logs (`tiled_logs`: `checkpoint` + `tile/data/...`), classic RFC 6962 logs (`get-sth` / `get-entries`), optional `certstream-server-go` WebSockets, NRD/seed ingestion, and `crt.sh` sweeps:

- **Per-Log `429` Backoff (`LogHealth`):** Throttled (`429`/`5xx`) or failing CT endpoints enter per-log exponential backoff honoring `Retry-After` headers without stalling healthy logs.
- **Pause-and-Snap Backpressure:** Polling pauses when `store.count_queued()` reaches `3,000` (`max_queued`) and snaps cursors forward to fresh entries on resume.
- **Stage 1 `DomainGate` & `TrancoIndex`:** Rejects allowlisted platforms, institutional TLDs, registrar parking hosts, and `infra_subdomains` (`mail.`, `autodiscover.`, `cpanel.`, `webmail.`), matches multilingual lexical/punycode/digit-mix signals, and optionally checks a 64-bit BLAKE2b-hashed `TrancoIndex` (~8 MB per million domains) that hard-drops Top `50k` (exempting subdomains of `paas_exempt_roots` such as `pages.dev` and `blogspot.com`) and demotes `50k-1M`.
- **Guarded `SanClusterIndex`:** Tracks focused multi-SAN certificates (`2 <= unique_apexes <= 10`, `<= 20` SANs) in a bounded TTL LRU cache; when any member classifies illegal (`>= 0.70`), up to `2` sibling hostnames per apex are promoted as `san_cluster` within a token-bucket rate budget.

## Pre-Filter & Continuous Crawl Pool

`prefilter_live_targets` in `sieve/crawler.py` runs concurrent system or DoH (`1.1.1.1`) DNS resolution, checks profile `sinkhole_ips`, probes TCP ports `443` and `80` (`timeout_s=1.5`), and passes `LiveTarget(record, ip)` forward.

`CrawlPool` maintains one headless Chromium instance (`--disable-gpu`, `memory_saving_mode=True`, `max_pages_before_recycle=300`) aborting `image`, `media`, `font`, and `stylesheet` requests.
In `sieve/run.py`, `14` persistent `_crawl_worker` coroutines pull `LiveTarget` items through `IpConcurrencyLimiter` (default `<= 2` concurrent tabs per origin IP) and a `70%` system RAM gate.
`is_blockpage` and `is_dead_or_parked_page` filter profile block pages, HTTP `>= 400` responses, empty shells, redirect stubs, and multilingual registrar parking pages prior to GPU inference.

## Classification, Evaluation & Export

`sieve/classify.py` defines a single `Classifier` protocol returning `ClassificationResult` (`category`, `target_match`, `detected_lang`, `confidence`, `classifier_id`, `latency_ms`, `est_cost_usd`).
`detect_language_hint` assigns a lightweight ISO-639-1 script/stopword hint, while `NliClassifier` runs `MoritzLaurer/bge-m3-zeroshot-v2.0` in FP16 micro-batches (`batch_size=16`, `torch.inference_mode()`) on CUDA.

`sieve/eval.py` benchmarks enabled backends on `data/eval/benchmark_set.jsonl` (120 balanced multilingual samples across 6 categories and 9 languages including hard negatives), reporting binary P/R/F1, macro-F1, per-category F1, per-language F1, latency percentiles, and estimated cost.
`sieve/metrics.py` writes sharded JSON artifacts under `data/scraped/<YYYY-MM-DD>/<category>/<hash[:2]>/<canonical_hash>.json` and run telemetry under `data/runs/<YYYY-MM-DD>/<run_id>/`.
`sieve/export.py` writes validated `batch_*.txt` files, `candidates.csv`, and `hits.jsonl`, while `sieve/enrich.py` provides optional out-of-band LLM note enrichment.
