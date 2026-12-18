<!-- Copyright (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# pysweep configs

| File | Flag | Declares |
|---|---|---|
| `sweep.yaml` | `--sweep` (required) | What to vary. |
| `general.yaml` | `--config` (optional) | How the sweep runs. Never expanded into combinations. |

Both are validated before the sweep starts: an unknown key, a wrong type or an
out-of-range value is a `ConfigError`.

## `sweep.yaml`

**`pre_bench`** prepares what every run shares, once, before the first run.
Single values only; it is not part of the product. Every run records the
declared target as `settings.requested.edp.vector_db.num_vectors` and, with EDP
enabled, the number of vectors EDP holds as
`settings.observed.edp.vector_db.num_vectors` (read after each deployment
combination is applied), which is at least the target and usually above it,
since whole files are loaded.

| Key | Meaning |
|---|---|
| `pre_bench.edp.vector_db.num_vectors` | Load the vector DB through EDP until it holds at least this many vectors: first the documents in `../documents.csv`, then Simple English Wikipedia, split by `../wikiparse.py`, two files at a time. Files already in EDP are not uploaded again; downloads are cached in `$PYSWEEP_SEED_CACHE` (default `~/.cache/pysweep/seed`) and retried 3 times, 10s apart. A document that still can't be downloaded is skipped with a warning (Project Gutenberg, for one, refuses some proxies); the Wikipedia dump is not, and seeding fails if the data runs out before the target. It never removes vectors: a DB already at or above the target is left as it is (logged as "nothing to seed", with a warning above 1.5× the target, since every run then records requested and observed counts that differ); use `../prepare_cleanup_vectors.sh` to start from an empty DB. |

Any other knob takes a single value (fixed for the whole sweep) or a list (one
dimension of the product). Runs = deployment combinations × client combinations;
the file here is (2 × 2) × (6 × 2) = 48 runs of 10 minutes, so with the two
model swaps and seeding 1M vectors it takes well over 8 hours.

**Deployment knobs** change the running RAG. Each is optional: omit it to leave
the deployment as it is. They are the outer loop, applied and verified once per
combination.

| Key | Meaning |
|---|---|
| `llms.model` | Catalog names (e.g. `llama3-8b-awq`) of `category: llm` entries in the deployment's `env/<env>/models-rag.yaml`. Each change undeploys the other LLMs, deploys the model through `./model-manager` with the size the installer's replica calculator gives it on this cluster (weights are downloaded on first use) and points the `chatqna` GMConnector's `Llm` step at it. The slowest knob, so it is the outermost loop. The original model and sizing are restored after the sweep. See [the README](../README.md#llmsmodel--sweeping-the-served-llm). |
| `llms.max_new_tokens` | Tokens the LLM may generate per request. |
| `retriever.k` | Documents the retriever fetches per query. |
| `reranker.top_n` | Of those, how many survive reranking and reach the prompt (the LLM's input length). Values above the live `k` all give the same prompt. |

**Client knobs** are `benchmark.py`'s options. All are required, so no run
silently falls back to the tool's defaults. They are the inner loop: each value
is one more load test, and nothing on the cluster changes.

| Key | Flag | Meaning |
|---|---|---|
| `question_file` | `-f` | Question corpus. A relative path is resolved against `pysweep_bench.py`'s directory, not the working directory. Checked before anything is applied. |
| `concurrency` | `-c` | Concurrent users. |
| `duration` | `-d` | Length of each run (`<number><s\|m\|h>`). |
| `worker_startup_delay` | `-u` | Stagger between worker starts; `0s` starts them all at once. |
| `failures_allowed` | `-e` | Failed requests tolerated before the run gives up. |
| `input_tokens` | `-x` | Pad/trim every question to this many tokens; `0` leaves them as written. |
| `warmup_requests` | `-w` | Requests per worker discarded as warmup. |
| `processes` | `-p` | Load processes the users are split across; `0` = one per 16 users (at most the CPU count). |
| `ramp` | `--ramp` | Spread the users' first requests over this time, on top of `worker_startup_delay`, e.g. `2s`. |
| `server` | `-s` | Optional. Default: the deployment's own ingress, `https://<base_domain_name>/api/v1/chatqna`. |
| `bearer_file` | `-b` | Optional. Default: tokens minted by pysweep and re-minted before every run. A supplied file is never refreshed. |

There is no `tokenizer` key: `-m` is derived from the model the deployment
serves, and declaring it is an error.

Every run adds a record to `results.json` and a row to
`benchmark_summary_results.csv` in `--summaries` (default `./results`); the
previous sweep's results there are deleted first.

## `general.yaml`

| Key | Default | Meaning |
|---|---|---|
| `display_kubernetes_client_logs` | `false` | Show the Kubernetes client's per-request and port-forward teardown log noise; for debugging connectivity. |
| `metadata` | `true` | Collect `metadata.commit_info` and `metadata.hardware` for `results.json` in the preflight; every part is then mandatory and a failure stops the sweep before anything runs. Needed for loading results into Elasticsearch. |
| `warmup_duration` | `5m` | Before the first deployment combination and after every `llms.model` change, run one load of this length that is not recorded, so the llm-d router has seen traffic on every LLM replica (right after a deploy it keeps short-answer traffic on the one replica that cached the shared system prompt first). `0s` turns it off. |
| `warmup_concurrency` | `128` | Users in that warm-up load. High on purpose: 64 users still left a cold replica idle in our measurements, 128 spread over all four. |
