## 2.0.5 (2026-11-27)

### Fix

- **routes**: a correction on an older message answers 409 Conflict, and the correction route is tested on the real pipeline
- **deps**: lock piighost 2.2.0, so /v1/anonymize/corrected merges an overlapping correction instead of answering 500
- **routes**: an oversized proxy body is refused with 413, not a misleading 'must be JSON' 400

## 2.0.4 (2026-10-08)

### Fix

- **app**: a configuration that needs a missing extra says how to add it to the image

## 2.0.3 (2026-10-08)

### Fix

- **docker**: a two-stage image without uv, and the CPU build of PyTorch when no GPU is found

## 2.0.2 (2026-10-08)

### Fix

- **deps**: piighost 2.1.0, and the patched multidict, pydantic-settings, litestar, urllib3, anyio and idna

## 2.0.1 (2026-10-08)

### Fix

- **proxy**: leave the developer's system prompt in clear
- **proxy**: refuse to restore through a placeholder factory that cannot be reversed

## 2.0.0 (2026-10-05)

### BREAKING CHANGE

- piighost-api needs piighost 2.0.

### Feat

- piighost-api on piighost 2.0 (#6)
- piighost-api on piighost 2.0
- a catalog reference starts the server and names its labels, the hub prefix still works
- the thread routes require a thread_id
- the default configuration runs every regex group of the piighost hub
- run on piighost 2.0, and serve a configuration straight from the hub
- **routes**: improve the placeholder note to stop the model inventing masked-value details
- **routes**: inject the guidance note into the first user message option
- **routes**: prepend a placeholder guidance note to the Anthropic proxy system prompt
- **app**: default PIIGHOST_ANTHROPIC_ANONYMIZE_SYSTEM to false
- **routes**: permissive Anthropic header forwarding and optional system anonymization
- **app**: register the Anthropic proxy and configurable upstream defaults
- **routes**: Anthropic Messages proxy router
- **routes**: Anthropic SSE per-index stream restorer
- **routes**: Anthropic request/response content-block walker
- **routes**: default upstream fallback and Anthropic header forwarding

### Fix

- dataset extract finds piighost 2.0 traces, and the env files name what the server reads
- **routes**: default the placeholder note OFF; a modified system prompt breaks client-fingerprint validation
- **routes**: relay upstream errors and rate-limit headers on the Anthropic proxy
- **routes**: stream returns 200 (not the @post default 201) and relay query params
- **routes**: drop all X-PIIGhost-* headers by prefix before forwarding upstream

### Refactor

- **routes**: extract shared relay helpers into _relay


- require piighost 2.0, and a gliner2 extra for model configurations

## 1.2.0 (2026-08-21)

### Feat

- **proxy**: mount the /openai router in the app
- **proxy**: completions, embeddings, moderations routes
- **proxy**: chat/completions streaming with token reassembly
- **proxy**: chat/completions non-streaming with ephemeral threading
- **proxy**: router scaffold and pure-relay passthrough
- **proxy**: body anonymize/deanonymize rewrite core
- **proxy**: upstream helpers and httpx/respx deps

### Fix

- **proxy**: anonymize the legacy completions suffix field

## 1.1.0 (2026-08-15)

### Feat

- **threads**: expose GET /v1/threads/{thread_id}/tokens

## 1.0.0 (2026-08-13)

Migrate the server to piighost 1.0 (the v2 rewrite). The routes now serve the
exact contract the piighost ``PIIGhostClient`` calls, so a remote pipeline drives
the server like a local one.

### BREAKING CHANGE

- Requires piighost >= 1.0.
- Corrected detections move from ``PUT /v1/detect`` to ``POST /v1/anonymize/corrected``, matching the client.
- ``POST /v1/deanonymize`` returns only ``{text}``; the redundant ``POST /v1/deanonymize/entities`` is removed, since v2 deanonymize does not return entities.
- ``POST /v1/anonymize`` accepts a ``role`` (user or assistant) and no longer depends on a cache, so there is no cached-mapping 404.
- ``DELETE /v1/threads/{id}`` now returns ``{messages, detections}`` instead of a bare 204.

### Feat

- **observation**: OpenTelemetry-native. The pipeline's spans export to any OTLP backend (Langfuse, Opik, Phoenix, ...) through the standard ``OTEL_*`` environment variables. The Langfuse and Opik piighost adapters are gone; use the ``observation`` extra.
- **labels**: ``GET /v1/labels`` now also returns the detector's label vocabulary, so a client can offer the full set of labels for human correction. Derived from the detector config: regex pattern keys (inline plus catalogs), NER/LLM declared labels, unioned across a composite.

### Changed

- Drop the dead ``langfuse`` and ``opik`` extras and the unused ``aiocache`` dependency.

## 0.9.0 (2026-06-10)

### BREAKING CHANGE

- the server now refuses to start without API keys unless PIIGHOST_ALLOW_ANONYMOUS=true.
- requires piighost >= 0.14. Lock refresh deferred until the lib release is published; local tests run against the editable sibling checkout.

### Feat

- **api**: wire the Redis cache for real via the [cache] TOML section
- **api**: fail-fast auth with PIIGHOST_ALLOW_ANONYMOUS opt-out; body size and rate limits
- **api**: DELETE /v1/threads/{thread_id} purge endpoint (right to be forgotten)

### Fix

- **api**: enforce auth guard at construction; validate rate-limit; surface compose knobs

### Refactor

- **api**: consume public piighost surface; dynamic version; manifest health

## 0.8.0 (2026-05-25)

### BREAKING CHANGE

- piighost-api serve no longer accepts a module:variable
positional argument. Pass --config <path.toml> or set PIIGHOST_CONFIG
in the environment. The /v1/config route is replaced by /v1/labels
with per-detector grouping. The piighost_api.loader module is removed
(responsibility moved to piighost.config.load_pipeline). pipeline.py
is replaced by pipeline.toml. PIPELINE_PATH env var renamed to
PIIGHOST_CONFIG.
- the /v1/config route is removed. /v1/labels returns
labels grouped by detector along with pipeline metadata.
- `piighost-api serve` no longer accepts a positional
`module:variable` argument. Pass a TOML config file via
`--config <path.toml>` or the `PIIGHOST_CONFIG` environment variable.
`_create_app` now reads `PIIGHOST_CONFIG` (Path) instead of
`PIIGHOST_PIPELINE` (module:variable string).
- ``make install-pypi`` is removed; use ``make install``
for the PyPI flow (which is now the default) or ``make dev-local`` for
the editable flow.

### Feat

- **api**: switch to piighost.config TOML loader
- **api**: replace /v1/config with /v1/labels
- **app**: load pipeline via piighost.config TOML loader
- **cli**: replace module:variable pipeline loader with --config TOML

### Fix

- **make**: make dev-local target the project venv and pull all extras
- **tests**: strip ANSI codes before asserting CLI help output
- **ci**: pass --no-sources to uv sync so CI ignores the local-dev path
- **detect**: propagate thread_id via _current_thread_id ContextVar

## 0.7.0 (2026-05-04)

### Feat

- **cli**: auto-load .env in dataset extract via python-dotenv
- **cli**: migrate to Typer and add 'dataset extract|metrics' subcommands
- **dataset**: add JSONL -> per-label P/R/F1 metrics primitives
- **dataset**: add Langfuse trace -> JSONL record shaping
- **deps**: add typer base dep and dataset extra (langfuse SDK)

### Fix

- **tests**: isolate dataset_extract missing-creds test from repo .env
- **cli**: friendly error when 'dataset' extra is not installed
- **docker**: drop conflicting --frozen + --no-sources combo

## 0.6.0 (2026-04-30)

### Feat

- add optional Langfuse/Opik observation backends

## 0.5.3 (2026-04-26)

## 0.5.2 (2026-04-20)

### Fix

- allow uv wheel cache to persist across runtime installs

## 0.5.1 (2026-04-16)

## 0.5.0 (2026-04-16)

### Feat

- add POST /v1/detect and PUT /v1/detect routes for entity correction

### Fix

- reorder OverrideDetectRequest fields to satisfy msgspec ordering

## 0.4.1 (2026-04-10)

### Fix

- use uv pip install instead of pip in entrypoint

## 0.4.0 (2026-04-07)

### Feat

- remove gliner2/torch from base deps, add EXTRA_PACKAGES and PIIGHOST_EXTRAS support

## 0.3.3 (2026-04-07)

### Fix

- run venv binary directly in CMD to avoid uv re-sync at startup

## 0.3.2 (2026-03-31)

### Perf

- use cpu-only torch to reduce docker image from ~5 GB to ~1.1 GB

## 0.3.1 (2026-03-30)

### Fix

- guard optional dependency imports (aiocache, faker, langgraph)

## 0.3.0 (2026-03-30)

### Fix

- guard optional dependency imports (aiocache, faker, langgraph)

## 0.3.0 (2026-03-30)

### Feat

- configurable Docker setup via .env with documented keyshield auth

## 0.2.0 (2026-03-30)

### Feat

- configurable Docker setup via .env with documented keyshield auth
- add CompositeDetector with GLiNER2 semantic labels and regex patterns (EU+US)
- add index, health, OpenAPI docs routes and HuggingFace cache volume

### Fix

- resolve pyrefly type-checking errors in tests

## 0.1.0 (2026-03-30)

### Feat

- **api**: Litestar REST server with anonymize/deanonymize/config endpoints
- **auth**: keyshield API key authentication via Litestar guards
- **loader**: dynamic pipeline loading (`module:variable` pattern like uvicorn)
- **cli**: `piighost-api serve` command with host/port/log-level options
- **docker**: Dockerfile + docker-compose with Redis cache
- **tests**: full e2e test suite with mocks (100% coverage)
