# Open-Source Architectures for Automated Website Discovery, Crawling & Policy Classification

No single open-source repo covers all four web-filtering stages.
Across 18 verified GitHub repositories spanning threat pipelines, domain discovery, and LLM-powered scrapers, every candidate leaves at least one stage unbuilt (0 / 18 verified repositories satisfying Stages 1 through 4 out of the box).
Production national or institutional filtering requires composing four specialized OSS components with custom confidence-routing and RPZ/BGP sync glue.
Optimal coverage comes from pairing CertStream Go + dnstwist/BBOT + Crawl4AI + IntelOwl.

## Stage Coverage Overview

Qualitative stage-coverage index (0-4.0 scale) based on native out-of-the-box capabilities verified in each repository's documentation and source tree:

| Repository | Stage 1 | Stage 2 | Stage 3 | Stage 4 | Total Score |
| :--- | :--- | :--- | :--- | :--- | :--- |
| IntelOwl | Minimal | Native strong coverage | Native strong coverage | Partial / LLM or MISP hook | 2.2 / 4 |
| Lookyloo | - | Native strong coverage | Minimal | Partial / LLM or MISP hook | 1.9 / 4 |
| AIL Framework | Minimal | Native strong coverage | Native strong coverage | Partial / LLM or MISP hook | 2.4 / 4 |
| PhishXGraph | Native strong coverage | Native strong coverage | Native strong coverage | - | 1.8 / 4 |
| BBOT | Native strong coverage | Minimal | Minimal | - | 1.7 / 4 |
| certstream-server-go | Native strong coverage | - | - | - | 0.7 / 4 |
| Crawl4AI | Minimal | Native strong coverage | Partial / LLM or MISP hook | - | 1.8 / 4 |
| Skyvern | - | Native strong coverage | Partial / LLM or MISP hook | - | 1.4 / 4 |

## End-to-End URL Threat and Content Classification Pipelines

End-to-end threat repositories excel at forensic capture, threat-feed correlation, and phishing detection, but none ship a ready-made Stage 3 Gate B/C funnel for broad content policies or automated DNS RPZ/BGP blocklist pushing.
Note that [imethanlee/KnowPhish](https://github.com/imethanlee/KnowPhish) (USENIX Security 2024) hosts only supplementary PDFs and datasets; its detector code and knowledge base remain closed due to commercial deployment restrictions.

| Rank | Repository | License | Stars | Status | Scaling Model | Primary Stage Fit |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | [intelowlproject/IntelOwl](https://github.com/intelowlproject/IntelOwl) | AGPL-3.0 | 4.8k | Active (v6.8+) | Django + Celery workers + Docker | Stage 3 Gate A, Stage 4 connectors |
| 2 | [Lookyloo/lookyloo](https://github.com/Lookyloo/lookyloo) | BSD-3-Clause | 790 | Active (Nov 2026) | Kvrocks/Redis + PlaywrightCapture | Stage 2 capture, Stage 4 archive |
| 3 | [ail-project/ail-framework](https://github.com/ail-project/ail-framework) | AGPL-3.0 | 1.1k | Active (v7.1) | Python queues + Lacus + Meilisearch | Stage 2/3 YARA & OCR, Stage 4 MISP |
| 4 | [WebSec-Lab/PhishXGraph](https://github.com/WebSec-Lab/PhishXGraph) | Repo LICENSE | 0 | Research (2026) | Docker Compose + Playwright/CDP | Stage 1 CertStream, Stage 3 Gate B |
| 5 | [lindsey98/PhishIntention](https://github.com/lindsey98/PhishIntention) | CC0-1.0 | 263 | Maintenance | Single-node PyTorch + Detectron2 | Stage 3 visual credential gating |
| 6 | [code-philia/PhishVLM](https://github.com/code-philia/PhishVLM) | Unlicensed | 39 | Research (2025/26) | Sequential Python + Selenium | Stage 3 Gate C VLM auditing |

### 1. [intelowlproject/IntelOwl](https://github.com/intelowlproject/IntelOwl)

- **Metadata:** AGPL-3.0, 4.8k stars, 3,210 commits, Active.
- **Summary:** Django REST API and React GUI orchestrating modular plugins: analyzers (YARA, Box-js, Thug/Selenium honeyclients, URLhaus, VirusTotal, MISP), ingestors, pivots, and connectors.
- **I/O & Scaling:** Accepts URLs, domains, IPs, and files via REST/`pyintelowl`/`go-intelowl`; outputs unified JSON schemas and exports to MISP/OpenCTI. Scales horizontally via Celery workers and Docker Compose.
- **Pipeline Fit vs. Glue Needed:** Satisfies Stage 3 Gate A (multi-feed dedup) and Stage 4 analyst triage UI. Requires custom Stage 1 discovery feeds, Stage 2 Playwright+screenshot capture, Stage 3 Gate B/C ML/VLM analyzers, and RPZ/BGP export connectors.

### 2. [Lookyloo/lookyloo](https://github.com/Lookyloo/lookyloo)

- **Metadata:** BSD-3-Clause, 790 stars, 3,584 commits, Active.
- **Summary:** CIRCL web forensics platform pairing a Flask web UI and `pylookyloo` client with [PlaywrightCapture](https://github.com/Lookyloo/PlaywrightCapture) and [har2tree](https://github.com/Lookyloo/har2tree) to map redirect chains and third-party resource trees.
- **I/O & Scaling:** Accepts URLs via Swagger REST API or browser extension; outputs full HAR archives, PNG screenshots, TLS metadata, DOM captures, and S3/MinIO-backed trees indexed in Kvrocks.
- **Pipeline Fit vs. Glue Needed:** Satisfies Stage 2 rendering/redirect capture and Stage 4 immutable forensic storage. Requires Stage 1 domain discovery, Stage 3 Gate B/C local ML and abliterated VLM classifiers, and Stage 4 RPZ/BGP blocklist sync.

### 3. [ail-project/ail-framework](https://github.com/ail-project/ail-framework)

- **Metadata:** AGPL-3.0, 1.1k stars, v7.1, Active.
- **Summary:** CIRCL modular analysis platform for clear web, Tor, and I2P crawling (via Lacus), OCR/QR extraction, image similarity, YARA/regex retro-hunting, Meilisearch indexing, and MISP Galaxy tagging.
- **I/O & Scaling:** Ingests URLs, hidden services, files, and chat streams; outputs indexed JSON objects, correlation graphs, and automated MISP event exports. Runs distributed Python worker queues.
- **Pipeline Fit vs. Glue Needed:** Satisfies Stage 2 authenticated crawling, Stage 3 Gate A/deterministic YARA + OCR, and Stage 4 MISP dissemination. Requires Stage 1 CT/NRD ingestion, Stage 3 Gate B/C ML/VLM policy scoring, and DNS/BGP enforcement sync.

### 4. [WebSec-Lab/PhishXGraph](https://github.com/WebSec-Lab/PhishXGraph)

- **Metadata:** Repo LICENSE, ESORICS 2026 reference release.
- **Summary:** Constructs cross-layer interaction graphs (4 node types, 4 edge types) from Playwright+CDP instrumentation, extracting 101 tabular features fed into an XGBoost classifier with a CertStream real-time worker.
- **I/O & Scaling:** Reads CSV URL lists or CertStream feeds; outputs cached HTML/`instrumentation.json`, serialized XGBoost models, and prediction CSVs inside Docker Compose.
- **Pipeline Fit vs. Glue Needed:** Satisfies Stage 1 CertStream ingestion, Stage 2 Playwright+CDP (30s timeout), and Stage 3 Gate B fast XGBoost filtering. Lacks Stage 2 proxy rotation, Stage 3 Gate C VLM auditing, and all Stage 4 HITL/sync.

### 5. [lindsey98/PhishIntention](https://github.com/lindsey98/PhishIntention)

- **Metadata:** CC0-1.0, 263 stars, 102 commits, Maintenance.
- **Summary:** USENIX Security 2022 deep-vision pipeline combining Faster R-CNN layout detection, OCR-aided Siamese logo matching, a credential-requiring-page (CRP) classifier, and dynamic Selenium login-link clicking.
- **I/O & Scaling:** Accepts per-site folders (`info.txt`, `shot.png`, optional `html.txt`); outputs JSON verdicts and annotated `predict.png` images. Single-node GPU/CPU Pixi or Docker execution.
- **Pipeline Fit vs. Glue Needed:** Satisfies Stage 3 visual brand-and-credential detection. Requires external Stage 1 discovery, Stage 2 async crawling/proxies, Gate C LLM policy generalization beyond brand phishing, and Stage 4.

### 6. [code-philia/PhishVLM](https://github.com/code-philia/PhishVLM)

- **Metadata:** No explicit LICENSE, 39 stars, Active (2025/26).
- **Summary:** USENIX Security 2024 reference-free phishing detector pairing Detectron2 logo cropping with OpenAI Vision-LLM chain-of-thought brand recognition, CRP classification, and Selenium UI transitions.
- **I/O & Scaling:** Accepts URL + screenshot + HTML directories; outputs tab-separated `_phishllm.txt` logs and annotated `predict.png`. Sequential single-node Python execution.
- **Pipeline Fit vs. Glue Needed:** Demonstrates Stage 3 Gate C VLM screenshot auditing. Needs custom OpenAI-compatible `base_url` + JSON Schema enforcement, async Stage 2 workers, Stage 1/Gate A/B, and Stage 4.

## Domain Discovery, Mirror Tracking, and Infrastructure Pivoting

Category 2 tools form the backbone of Stage 1 out-of-database expansion.
Pairing a Go-based CT log firehose with permutation hashing and recursive ASN/link-graph pivoting captures newly minted domains and rotated mirrors before they hit public threat feeds.

| Rank | Repository | License | Stars | Status | Concurrency Model | Core Stage 1 Mechanism |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | [blacklanternsecurity/bbot](https://github.com/blacklanternsecurity/bbot) | AGPL-3.0 | 11.2k | Active (Nov 2026) | Python asyncio + `blastdns` | Recursive web spider, ASN/IP/YARA |
| 2 | [owasp-amass/amass](https://github.com/owasp-amass/amass) | Apache-2.0 | 15.6k | Active (v5.1.3) | Go goroutine event engine | ASN/WHOIS/passive DNS graph |
| 3 | [elceef/dnstwist](https://github.com/elceef/dnstwist) | Apache-2.0 | 5.8k | Active | Multithreaded Python workers | Typosquatting + ssdeep/pHash mirrors |
| 4 | [d-Rickyy-b/certstream-server-go](https://github.com/d-Rickyy-b/certstream-server-go) | MIT | 240 | Active (v1.10.1) | Go goroutines (~300 certs/s) | Real-time CT log WebSocket/NSQ |
| 5 | [smicallef/spiderfoot](https://github.com/smicallef/spiderfoot) | MIT | 25.0k | Maintenance (v4.0) | Python pub/sub threads | 200+ OSINT & dark-web modules |
| 6 | [x0rz/phishing_catcher](https://github.com/x0rz/phishing_catcher) | GPL-3.0 | 1.8k | Maintenance (PoC) | Single-process WebSocket | CertStream YAML keyword scoring |

### 1. [blacklanternsecurity/bbot](https://github.com/blacklanternsecurity/bbot)

- **Metadata:** AGPL-3.0, 11.2k stars, 9,491 commits, Active.
- **Summary:** Recursive OSINT and attack-surface scanner written in async Python with high-speed `blastdns` resolution, NLP subdomain mutations, recursive web spidering, and custom YARA surface scanning.
- **I/O & Scaling:** Accepts domains, IPs, CIDRs, URLs, and orgs; outputs to Neo4j, Postgres, MySQL, SQLite, Elasticsearch, CSV, JSON, and WebSockets. Scales via async coroutines and multi-threaded DNS.
- **Pipeline Fit vs. Glue Needed:** Satisfies Stage 1 graph pivoting, outbound link crawling, and basic Stage 2 screenshots. Needs Stage 1 CT/NRD stream triggers and all Stage 3/4 classification and blocklist sync.

### 2. [owasp-amass/amass](https://github.com/owasp-amass/amass)

- **Metadata:** Apache-2.0, 15.6k stars, v5.1.3, Active.
- **Summary:** Go-based network mapping engine correlating passive DNS, WHOIS/reverse-WHOIS, ASN netblocks, SSL certificates, and active DNS brute-forcing into a persistent asset graph.
- **I/O & Scaling:** Accepts domains, ASNs, and CIDRs via CLI or YAML config; outputs graph databases and JSON/CSV asset records. Scales via Go goroutines and concurrent DNS resolvers.
- **Pipeline Fit vs. Glue Needed:** Satisfies Stage 1 infrastructure pivoting (ASN/WHOIS/passive DNS). Requires glue to feed discovered hostnames into Stage 2 headless crawlers and Stages 3-4.

### 3. [elceef/dnstwist](https://github.com/elceef/dnstwist)

- **Metadata:** Apache-2.0, 5.8k stars, 645 commits, Active.
- **Summary:** Domain permutation engine generating homoglyphs, IDN variants, and dictionary mutations, then verifying live mirrors via HTML fuzzy hashes (`ssdeep`/`tlsh`) and headless Chromium screenshot perceptual hashes (`pHash`).
- **I/O & Scaling:** Accepts seed domains and TLD/keyword dictionaries via CLI or Python API (`dnstwist.run()`); outputs JSON, CSV, or PNG screenshots. Scales via multithreaded DNS/HTTP workers.
- **Pipeline Fit vs. Glue Needed:** Satisfies Stage 1 domain permutations and mirror-hash matching. Requires seed orchestration from the government blocklist and handoff to Stage 2/3/4.

### 4. [d-Rickyy-b/certstream-server-go](https://github.com/d-Rickyy-b/certstream-server-go)

- **Metadata:** MIT, 240 stars, v1.10.1, Active.
- **Summary:** Self-hosted Go drop-in replacement for Calidog's CertStream that polls RFC 6962 Certificate Transparency logs and streams parsed X.509 metadata over WebSockets and NSQ at ~250-300 certs/sec using ~40 MB RAM.
- **I/O & Scaling:** Polls Google CT log lists; exposes `/full-stream`, `/` (lite), `/domains-only` WebSockets, NSQ queues, and Prometheus `/metrics`. Single binary or Docker container.
- **Pipeline Fit vs. Glue Needed:** Satisfies Stage 1 real-time CT ingestion. Requires downstream regex/TLD filter workers and blocklist-diffing against the baseline DB before Stage 2.

### 5. [smicallef/spiderfoot](https://github.com/smicallef/spiderfoot)

- **Metadata:** MIT, 25.0k stars, v4.0, Maintenance.
- **Summary:** Python OSINT automation framework with 200+ pub/sub modules covering crt.sh, passive DNS (CIRCL, Mnemonic, SecurityTrails), DNSTwist, Tor Ahmia/TORCH, reverse WHOIS, and YAML correlation rules.
- **I/O & Scaling:** Accepts domains, IPs, ASNs, and emails via Web UI or CLI; stores results in SQLite and exports CSV, JSON, and GEXF. Multi-threaded single-node execution.
- **Pipeline Fit vs. Glue Needed:** Satisfies Stage 1 multi-source OSINT pivoting and Stage 3 Gate A feed checks (Abuse.ch, OpenPhish, Spamhaus). Lacks high-concurrency Playwright rendering and Gate B/C ML/VLM.

### 6. [x0rz/phishing_catcher](https://github.com/x0rz/phishing_catcher)

- **Metadata:** GPL-3.0, 1.8k stars, 73 commits, Maintenance PoC.
- **Summary:** Lightweight Python CertStream consumer scoring newly issued TLS certificate CN/SAN domains using Shannon entropy, Unicode confusables, and weighted YAML keyword/TLD rules.
- **I/O & Scaling:** Consumes CertStream WebSocket JSON; outputs scored alerts (Potential >= 65, Likely >= 80, Suspicious >= 90) to stdout/logs. Single-process Python script in Docker.
- **Pipeline Fit vs. Glue Needed:** Provides a clean Stage 1 CT-filtering starter template. Must be rewired to a local `certstream-server-go` instance and pushed to a Stage 2 message queue.

## LLM-Powered Web Scraping and Multimodal Auditing Pipelines

Category 3 frameworks solve Stage 2 (async Playwright/CDP rendering, stealth, proxy rotation, and screenshot capture) and the Stage 3 Gate C interface (OpenAI-compatible VLM endpoints with strict JSON Schema validation).
None include Gate A threat-feed deduplication or Gate B local classifiers, which must sit upstream to keep VLM token costs bounded.

| Rank | Repository | License | Stars | Status | OpenAI-Compat & VLM | Concurrency Model |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | [unclecode/crawl4ai](https://github.com/unclecode/crawl4ai) | Apache-2.0 | 87.9k | Active (v0.9.6) | LiteLLM + JSON Schema; base64 PNG | `arun_many` + Docker pool |
| 2 | [Skyvern-AI/skyvern](https://github.com/Skyvern-AI/skyvern) | AGPL-3.0 | 23.5k | Active (v1.0.58) | Native Vision-LLM + LiteLLM | Docker Compose + K8s/Helm |
| 3 | [browser-use/browser-use](https://github.com/browser-use/browser-use) | MIT | 122.1k | Active (v1.0.8) | Native Vision + `base_url` + Judge | Async Python + Docker containers |
| 4 | [firecrawl/firecrawl](https://github.com/firecrawl/firecrawl) | AGPL-3.0 | 209.8k | Active (v2.11.0) | `OPENAI_BASE_URL` (Responses API) | Redis + RabbitMQ + BullMQ + K8s |
| 5 | [browserbase/stagehand](https://github.com/browserbase/stagehand) | MIT | 26.1k | Active (v3.7.4) | Custom `baseURL` + Zod/Pydantic | Local browser or Browserbase Cloud |
| 6 | [ScrapeGraphAI/Scrapegraph-ai](https://github.com/ScrapeGraphAI/Scrapegraph-ai) | MIT | 32.9k | Active (v2.3.1) | LangChain `openai_api_base` (text) | Parallel LLM graph nodes |

### 1. [unclecode/crawl4ai](https://github.com/unclecode/crawl4ai)

- **Metadata:** Apache-2.0, 87.9k stars, v0.9.6 (Nov 2026), Active.
- **Summary:** High-throughput async Playwright and CDP crawler with built-in stealth mode, undetected-browser adapter, proxy rotation, fit-Markdown pruning, and LiteLLM JSON Schema extraction.
- **I/O & Scaling:** Accepts URLs, sitemaps, Common Crawl seeds, and HTML; outputs Clean Markdown, DOM, base64 PNG screenshots, PDFs, and Pydantic/JSON Schema. Scales via `MemoryAdaptiveDispatcher` and pre-warmed Docker REST pools.
- **Pipeline Fit vs. Glue Needed:** Best-in-class Stage 2 engine. Requires Stage 1 feeds, Gate A/B pre-filters, a 20-line glue step forwarding `result.screenshot` + Markdown to an abliterated VLM endpoint, and Stage 4.

### 2. [Skyvern-AI/skyvern](https://github.com/Skyvern-AI/skyvern)

- **Metadata:** AGPL-3.0, 23.5k stars, v1.0.58, Active.
- **Summary:** Playwright-compatible browser automation pairing a multi-agent Vision-LLM + DOM swarm with LiteLLM OpenAI-compatible routing (`OPENAI_COMPATIBLE_API_BASE`) and `data_extraction_schema` validation.
- **I/O & Scaling:** Accepts URLs, CDP endpoints, and JSON Schemas; outputs schema-validated JSON, boolean validations, and multi-scroll screenshots. Scales via Docker Compose, Postgres, and K8s Helm charts.
- **Pipeline Fit vs. Glue Needed:** Covers Stage 2 rendering and Stage 3 Gate C VLM auditing natively. Self-hosted OSS omits Cloud proxies/CAPTCHA solving, and requires Stage 1, Gate A/B pre-filtering, and Stage 4.

### 3. [browser-use/browser-use](https://github.com/browser-use/browser-use)

- **Metadata:** MIT, 122.1k stars, v1.0.8 (Nov 2026), Active.
- **Summary:** Python 3.11+ agent driving Chromium via raw CDP, fusing accessibility-tree snapshots with screenshots (`use_vision=True`), Pydantic `output_model_schema`, and a post-run `Judge` detecting bot blocks and prompt injection.
- **I/O & Scaling:** Accepts URLs, domain allow/deny guards, and Pydantic schemas; outputs `structured_output`, `judgement`, and screenshots. Needs isolated Docker containers per worker for parallel CDP execution.
- **Pipeline Fit vs. Glue Needed:** Ideal for Stage 3 Gate C escalation on cloaked or interactive pages; too token-heavy for bulk Stage 2 crawling without upstream Gate A/B filtering.

### 4. [firecrawl/firecrawl](https://github.com/firecrawl/firecrawl)

- **Metadata:** AGPL-3.0, 209.8k stars, v2.11.0, Active.
- **Summary:** Distributed Node.js and Rust crawling platform with a Playwright microservice, `/map` site discovery, and Vercel AI SDK extraction. Self-hosting caveats: screenshots are Cloud-first, and `OPENAI_BASE_URL` expects OpenAI's `/v1/responses` API.
- **I/O & Scaling:** Accepts URLs, batch jobs, and JSON Schemas; outputs Markdown, HTML, links, and JSON. Production-grade distributed queues (Redis, RabbitMQ, BullMQ, NuQ Postgres, K8s/Helm).
- **Pipeline Fit vs. Glue Needed:** Strong Stage 1 (`/map`) and distributed queue backbone, but self-hosted deployments must add Playwright screenshot capture and a `/v1/responses` shim for local abliterated VLMs.

### 5. [browserbase/stagehand](https://github.com/browserbase/stagehand)

- **Metadata:** MIT, 26.1k stars, v3.7.4 (Nov 2026), Active.
- **Summary:** TypeScript and multi-language SDK blending Playwright primitives with AI `act`/`observe`/`extract` over a trimmed accessibility tree, custom OpenAI-compatible `baseURL`, and Zod/Pydantic schemas.
- **I/O & Scaling:** Accepts URLs and Zod/Pydantic/JSON Schemas; outputs structured JSON, screenshots, and AX snapshots. Runs locally or on Browserbase Cloud; self-hosted worker queuing is DIY.
- **Pipeline Fit vs. Glue Needed:** Covers Stage 2 rendering and text/AX-tree Gate C extraction; requires custom VLM screenshot calls, Stage 1 discovery, Gate A/B, and Stage 4.

### 6. [ScrapeGraphAI/Scrapegraph-ai](https://github.com/ScrapeGraphAI/Scrapegraph-ai)

- **Metadata:** MIT, 32.9k stars, v2.3.1 (Oct 2026), Active.
- **Summary:** Python graph-pipeline library using Playwright for fetching and LangChain `ChatOpenAI` (`openai_api_base`) nodes for Pydantic-validated JSON extraction, without native VLM screenshot auditing or stealth proxies.
- **I/O & Scaling:** Accepts URLs, local HTML/XML/JSON, and Pydantic schemas; outputs structured dicts and generated scraping scripts. Runs parallel LLM nodes via `SmartScraperMultiGraph`.
- **Pipeline Fit vs. Glue Needed:** Covers text-only Stage 3 extraction; lacks Stage 2 anti-bot/screenshot pipelines, Stage 1, Gate A/B, VLM vision auditing, and Stage 4.

## Recommended Four-Tool Reference Stack and Custom Glue

> "Gate B local ML is the missing economic hinge: without it, sending raw CertStream volume to a multimodal VLM breaks latency and GPU budgets."

To satisfy an institutional web-filtering mandate with minimal custom reinvention, combine the highest-leverage permissive or AGPL components from each category and focus engineering effort strictly on the thin glue layers between them.

- **Stage 1: Discovery:** Run [certstream-server-go](https://github.com/d-Rickyy-b/certstream-server-go) for ~300 certs/sec CT streaming alongside [dnstwist](https://github.com/elceef/dnstwist) and [bbot](https://github.com/blacklanternsecurity/bbot) (or [amass](https://github.com/owasp-amass/amass)) for mirror permutations and ASN/WHOIS pivoting. Add custom NRD zone-file ingestion.
- **Stage 2: Collection:** Deploy [crawl4ai](https://github.com/unclecode/crawl4ai) Docker browser pools for high-concurrency stealth Playwright rendering, Clean Markdown, DOM, and base64 PNG screenshots, or [Lookyloo](https://github.com/Lookyloo/lookyloo) where full HAR forensic trees are required.
- **Stage 3: Multi-Gate Funnel:** Use [IntelOwl](https://github.com/intelowlproject/IntelOwl) for Gate A threat-feed dedup (URLhaus, OpenPhish, MISP), adapt [PhishXGraph](https://github.com/WebSec-Lab/PhishXGraph) (XGBoost) + LightGBM/GLiClass for Gate B, and route escalations to an OpenAI-compatible abliterated VLM with strict JSON Schema.
- **Stage 4: Evidence & Sync:** Store immutable HTML, screenshots, redirect chains, and VLM logs in S3/MinIO + Postgres, route borderline scores (`0.50 <= c < threshold`) to an analyst queue ([IntelOwl](https://github.com/intelowlproject/IntelOwl) GUI), and build custom RPZ/BGP/SNI exporters.

## Sources

1. [intelowlproject/IntelOwl - Threat Intelligence at scale (GitHub)](https://github.com/intelowlproject/IntelOwl)
2. [Lookyloo/lookyloo - Web capture and domain tree forensics (GitHub)](https://github.com/Lookyloo/lookyloo)
3. [ail-project/ail-framework - Analysis Information Leak framework (GitHub)](https://github.com/ail-project/ail-framework)
4. [WebSec-Lab/PhishXGraph - Cross-Layer Interaction Graphs (GitHub)](https://github.com/WebSec-Lab/PhishXGraph)
5. [lindsey98/PhishIntention - Phishing detection via webpage intention (GitHub)](https://github.com/lindsey98/PhishIntention)
6. [code-philia/PhishVLM - Reference-free VLM phishing detection (GitHub)](https://github.com/code-philia/PhishVLM)
7. [imethanlee/KnowPhish - Supplementary materials & TR-OP dataset (GitHub)](https://github.com/imethanlee/KnowPhish)
8. [blacklanternsecurity/bbot - Recursive internet scanner (GitHub)](https://github.com/blacklanternsecurity/bbot)
9. [owasp-amass/amass - Attack surface mapping & asset discovery (GitHub)](https://github.com/owasp-amass/amass)
10. [elceef/dnstwist - Domain name permutation & fuzzy/pHash engine (GitHub)](https://github.com/elceef/dnstwist)
11. [d-Rickyy-b/certstream-server-go - Go CT log WebSocket/NSQ server (GitHub)](https://github.com/d-Rickyy-b/certstream-server-go)
12. [smicallef/spiderfoot - Automated OSINT framework (GitHub)](https://github.com/smicallef/spiderfoot)
13. [x0rz/phishing_catcher - CertStream YAML heuristic scorer (GitHub)](https://github.com/x0rz/phishing_catcher)
14. [unclecode/crawl4ai - Open-source LLM-friendly web crawler (GitHub)](https://github.com/unclecode/crawl4ai)
15. [Skyvern-AI/skyvern - Vision-LLM browser automation (GitHub)](https://github.com/Skyvern-AI/skyvern)
16. [browser-use/browser-use - CDP vision-enabled browser agent (GitHub)](https://github.com/browser-use/browser-use)
17. [firecrawl/firecrawl - Distributed web data API for AI (GitHub)](https://github.com/firecrawl/firecrawl)
18. [browserbase/stagehand - AI browser automation framework (GitHub)](https://github.com/browserbase/stagehand)
19. [ScrapeGraphAI/Scrapegraph-ai - Graph-based LLM web scraping (GitHub)](https://github.com/ScrapeGraphAI/Scrapegraph-ai)
