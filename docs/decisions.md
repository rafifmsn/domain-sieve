# Architectural Decisions

Record of production design choices and rejected alternatives for `domain-sieve`.

## Scope, Profiles & Language Agnosticism

- **Profile-driven taxonomy and regional overlays (`profiles/*.toml`):**
  Hardcoding one country's sinkhole IPs, block-page strings, and slang regexes inside core Python modules creates lock-in and breaks reuse.
  Moving taxonomy aliases, multilingual discovery tokens, parking signatures, and regional network rules into stdlib `tomllib` profiles (`profiles/default.toml`, `profiles/id.toml`) keeps the core engine global while preserving full local ISP sinkhole and slang support when `--profile id` is selected.
- **Multilingual zero-shot NLI with English hypotheses:**
  `NliClassifier` (`MoritzLaurer/bge-m3-zeroshot-v2.0`) scores English intent-aligned hypotheses cross-lingually across 100+ languages without per-language translation pipelines.
  In `profiles/id.toml`, text obfuscation normalization remains restricted to pure-target leetspeak expansions because mixing English tokens into non-English premises degraded NLI `Macro F1`.

## Discovery, Tiled CT & Rank Filtering

- **Static/Tiled CT (`tiled_logs`) alongside RFC 6962 polling and per-log `429` backoff:**
  Most 2026 CT certificates land in CDN-backed Static/Tiled CT logs rather than classic `get-entries` endpoints, while classic logs aggressively return HTTP `429`.
  Polling `tiled_logs` (`checkpoint` + `tile/data/...`) alongside RFC 6962 with per-log `LogHealth` exponential backoff (`Retry-After`) recovers modern CT coverage without needing an external broker.
- **Tiered, PaaS-exempt `TrancoIndex` over naive Top-1M subtraction:**
  Blindly dropping all Top-1M eTLD+1 roots suppresses high-traffic abuse domains (100k-1M), compromised mid-tier sites, and subdomains hosted on multi-tenant PaaS roots (`pages.dev`, `blogspot.com`, `workers.dev`, `vercel.app`).
  `TrancoIndex` (64-bit BLAKE2b sorted arrays, ~8 MB/1M domains) hard-drops only Top `50k` non-PaaS roots and demotes `50k-1M` to `PRIORITY_LOW`, while never dropping `seed`, `ring`, or `san_cluster` items.
- **Guarded `SanClusterIndex` over blind SAN fan-out:**
  Multi-tenant CDN/LE certificates bundle dozens of unrelated domains; promoting all siblings on one hit floods a single-node browser pool.
  `SanClusterIndex` indexes only focused certificates (`2 <= unique_apexes <= 10`, `<= 20` SANs), caps promotions to `2` hosts per apex under a per-minute token budget, and gates siblings through allowlists and Tranco before enqueueing.
- **Skip generic global malware/phish feeds (`URLhaus`, `OpenPhish`, `PhishTank`, `Spamhaus DROP`):**
  Those feeds skew heavily toward raw `IP:port` malware C2s, compromised benign CMS paths, or Western brand phishing with restrictive commercial/API access.
- **Pause-and-snap backpressure and `O(1)` `canonical_key` dedup:**
  When `store.count_queued()` reaches `3,000`, `poll_ct_logs` pauses and snaps forward on resume instead of deleting queued SQLite rows, while `seen_keys` rejects cross-source duplicates in `O(1)` time.

## Fetching & Concurrency

- **Single `crawl4ai` renderer over raw HTTP (`httpx`/`curl_cffi`) pre-fetching:**
  Modern abuse sites use JS redirects, SPA shells, and WAF/TLS challenges where raw HTTP clients return decoy pages or require double classification paths.
  Maintaining one `crawl4ai` pool (`--disable-gpu`, `image`/`media`/`font`/`stylesheet` route blocking, `max_pages_before_recycle=300`) preceded by async DNS + TCP `443`/`80` liveness avoids dual-extractor drift.
- **Continuous `crawl_one` workers with `IpConcurrencyLimiter`:**
  Replacing `arun_many` batch barriers with `14` independent `crawl_one` workers raised measured live throughput from `6.3` to `220.9` pages/min, and capping concurrent tabs to `<= 2` per origin IP prevents SAN siblings on shared hosting from triggering `429`s or tarpits.

## Classification, Evaluation & Output

- **Single local NLI classifier (`bge-m3-zeroshot-v2.0`) over multi-stage cascades:**
  FP16 CUDA inference runs at `$0.00` marginal cost and ~`163-190ms` median latency per page, with `JevClassifier` retained for A/B comparison.
- **Three-layer evaluation framing:**
  Offline `sieve/eval.py` benchmarks 120 balanced samples across 9 languages and 6 categories with per-category and per-language F1, designed to pair with live funnel-yield metrics and post-run precision audits.
- **Decoupled export without portal lock-in:**
  `sieve/export.py` writes validated URL batches, `candidates.csv`, and `hits.jsonl`, leaving any downstream rate-limited submission logic to external consumers reading SQLite WAL or `hits.jsonl`.
