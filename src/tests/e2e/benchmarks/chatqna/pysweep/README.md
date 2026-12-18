<!-- Copyright (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# pysweep

Declarative configuration sweeps / benchmarking for the ChatQNA (Intel Enterprise
RAG) deployment. pysweep's core promise is that you always know **what
configuration was actually tested**: each tunable is modelled as a `Property`
that can `read` the deployment's observed state, `apply` a desired value, and
report whether the desired value `is_satisfied`.

See [`DESIGN.md`](./DESIGN.md) for the full architecture (the `Property` / `Plane`
model, the two config planes, the combination strategy, and the authorization &
access requirements). This README covers **how to run the tests** and the
environment gotchas.

## Layout

| Path | What it is |
|---|---|
| `pysweep_bench.py` | Sweep runner: load config → apply/converge/verify each deployment combination → run one load test per client combination, reusing `benchmark.py`. |
| `config.py` | Pydantic-validated configs: `load_config()` / `SweepConfig` (+ the `deployment_combinations()` and `client_combinations()` cartesian `product` expansions) and `load_run_config()` / `RunConfig`. |
| `results.py` | Run records, `results.json` and the summary CSV. |
| `client_args.py` | Adapter mirroring `benchmark.py`'s CLI options as sweep knobs. Not properties — no plane, nothing to apply or read back; see below. |
| `pre_bench/` | Done once before the first run: `run_pre_bench()` in `__init__.py`, and `seed.py`, which loads the vector DB through EDP up to `pre_bench.edp.vector_db.num_vectors`. |
| `properties/` | Deployment knobs: `base.py` (the `Property` interface and `Plane` enum) and one module per knob: `max_tokens.py` (`MaxNewTokens`, LLM `max_new_tokens`), `retriever_k.py` (`RetrieverK`, the retriever's `k`) and `reranker_top_n.py` (`RerankerTopN`, how many reranked documents reach the prompt) on the Runtime-API plane, and `llm_model.py` (`LlmModel`, the served LLM) on the K8s-spec plane. |
| `cluster/deployment.py` | Reads the deployment from the cluster the kubeconfig points at: the domain (the `keycloak.<domain>` HTTPRoute), whether EDP is deployed (`edp-backend` Ready), and the ChatbotToolkit users' credentials (Secret `keycloak/chattool-credentials`). `--domain` / `--edp` override; every run's `metadata.deployment` records each value and whether it came from the cluster or an override. |
| `cluster/auth.py` | `KubernetesAccess` (side-effect-free RBAC preflight via `SelfSubjectAccessReview`), `keycloak_helper()` (the maintained `KeycloakHelper`, for user tokens, with its credentials from the Secret) and `client_token_lifespan()` (a sweep-long access-token lifespan for the UI client, restored afterwards). |
| `cluster/fingerprint.py` | `system_fingerprint` client. `HelperFingerprintClient` adapts the suite's `FingerprintApiHelper`; `PortForwardTransport` / `IngressTransport` cover deployments the helper can't reach. |
| `cluster/served_model.py` | `ServedModel`: reads the model the pipeline is **observed** to generate with, out of the running `llm-usvc` pods. Not a knob — the runner uses it to pick the benchmark's tokenizer. |
| `cluster/vector_db.py` | Reads the vector DB's state from EDP (ingested vectors, files in progress); every run records the observed count as `settings.observed.edp.vector_db.num_vectors`. |
| `cluster/served_tokenizer.py` | `fetch_tokenizer()`: copies the tokenizer files (`tokenizer.json`, `tokenizer_config.json`, …) out of a running model-server pod of the served model, from its KServe model mount, into a local directory the benchmark loads. |
| `cluster/model_catalog.py` | Reader for the model-manager catalog (`models-rag.yaml` / `models.yaml`) that `llms.model` deploys from; the preflight also loads each swept model's tokenizer from its HuggingFace repo id there, to check its chat template. |
| `cluster/model_manager.py` | Thin wrapper over the ai-solutions `./model-manager` CLI (`deploy` / `--dry-run` / `undeploy`), run against the env's `models-rag.yaml` the way `app_inference_models` runs it. |
| `cluster/gmconnector.py` | The `GMConnector` binding and JSON patches of a step's `internalService.config`, which GMC turns into container env vars. |
| `provenance/` | The results' `metadata`: `collect_metadata()` in `__init__.py`, `commit_info.py` (the checked-out commit) and `hardware.py` (the CPU, memory and OS of the node serving the model; SPR or GNR only). |
| `provenance/paths.py` | The checkout's repo root, for the commit info, and where the installed environment's files (the model catalog) are looked for (deploy root derived from the checkout's location). |
| `configs/sweep.yaml` | Sweep config (`--sweep`): what to vary. Keys are described in [`configs/README.md`](./configs/README.md). |
| `configs/general.yaml` | Run config (`--config`): how to run. |

Every module in `properties/` except `base.py` defines one knob: a `Property`
subclass bound to a YAML leaf in `config.py`.

The **e2e tests live with the rest of the validation suite** at
`src/tests/e2e/validation/pysweep/`, not inside this package. That keeps them in
the shared allure report and lets them reuse the suite's session fixtures
(`k8s_helper`, `keycloak_helper`, `fingerprint_api_helper`). It also avoids a
directory named `tests` shadowing the top-level `tests` package.

## Why these tests exist (DESIGN.md objective 6)

Every property has an e2e test that exercises `read` / `apply` / `is_satisfied`
against the **live deployment**. If the deployment's contract drifts (an endpoint
path, a payload shape, a `values` response key, an RBAC grant), the test
fails **here** — before a benchmark silently runs against the wrong
configuration. When the cluster or the API is unreachable the tests `skip`
(runtime `pytest.skip`, not a static marker), so they degrade gracefully in
environments without a live ChatQNA install.

## Sweep config (YAML)

A sweep is declared in YAML and validated by `config.load_config()`:

```yaml
llms:                                      # DEPLOYMENT knobs: optional, outer loop
  model: [llama3-8b-awq, qwen3-14b-awq]    # catalog names; each one is a redeploy
  max_new_tokens: [128, 256, 512]          # a list -> one product dimension

retriever:
  k: 10                                    # documents fetched per query

reranker:
  top_n: 7                                 # of those, how many reach the prompt

client:                                    # CLIENT knobs: required, inner loop
  question_file: ../questions-short.csv    # relative to pysweep_bench.py, not the CWD
  concurrency: [1, 16, 128]                # a list -> the innermost dimension
  duration: 3m
  worker_startup_delay: 0s
  # no 'tokenizer': -m is derived from the served model (see below)
  failures_allowed: 200
  input_tokens: 128
  warmup_requests: 1
  processes: 0
  ramp: 2s
```

- A **single value** is fixed across the sweep; a **list** contributes one
  dimension to a cartesian `product` (see DESIGN.md).
- Each YAML leaf is **bound to its implementation on the field itself** — a
  `Property` class for deployment knobs
  (`Annotated[..., PropertyBinding(MaxNewTokens)]`, so `llms.max_new_tokens`
  statically resolves to `MaxNewTokens`) or a `benchmark.py` flag for client knobs
  (`Annotated[..., CONCURRENCY]`). No name-string registry to drift either way.
- **Every deployment knob is optional.** Omit a key to leave that knob untouched.
- **Every client knob is required** (except `server` / `bearer_file`) — see below.
- **Any deviation from the schema raises `ConfigError`**: an unknown key
  (`extra="forbid"`), a wrong type, an out-of-range value (`max_new_tokens` is a
  `PositiveInt`, `duration` must match `<number><s|m|h>`), or malformed YAML — all
  *before* a sweep starts.

```python
from tests.e2e.benchmarks.chatqna.pysweep.config import load_config

cfg = load_config("path/to/sweep.yaml")
for combination in cfg.deployment_combinations():  # deployment: apply + verify
  for setting in combination:  # setting.path, setting.property_cls, setting.value
    ...
  for client_combination in cfg.client_combinations():  # then load, per scenario
    for setting in client_combination:  # setting.path, setting.arg, setting.value
      ...
```

Adding a deployment knob = add one optional, `PropertyBinding`-annotated field to
the relevant section model in `config.py` (and ship the property's e2e test).
Adding a client knob = add a `ClientArg` for the new `benchmark.py` option and one
annotated field on `ClientConfig`.

### `client:` — the load generator's parameters

Every option of `benchmark.py` is mirrored in `client_args.py`, and each one that is
genuinely a choice appears as a `client:` knob. They behave like knobs where it
matters — each value is a distinct test scenario and they expand into a `product` —
but they are deliberately **not** `Property` instances and have **no `Plane`**:

| A `Property` does | A client knob |
|---|---|
| `apply()` mutates the deployment | Nothing to mutate; the value is an argument to a process about to start. |
| `wait_until_ready()` waits out a rollout / reconcile | Nothing to wait for. |
| `read()` returns **observed** state from the live system | Nothing to observe. A "read" could only echo the value pysweep already holds — exactly the spec-read the `Property` contract forbids, which would make the preflight tautological. |

Modelling them as a third `Plane` would have required a `Property` whose three
methods are all vacuous, quietly weakening the invariant that makes "what was
tested" trustworthy for the knobs that *do* have observable state. So they get
their own adapter instead, and still receive schema validation, product expansion,
result-file naming, and a recorded snapshot.

**They are required, unlike deployment knobs.** An omitted deployment knob means
"leave it alone" — a meaningful, observable state. An omitted client knob has no
such reading: the load test would run anyway on `benchmark.py`'s defaults (`-c 32`,
`-d 30m`, `-x 0`) and the result CSV records none of it. Requiring them keeps every
result attributable to a configuration someone wrote down, and makes the sweep
config the single source of truth — a client flag passed after `--` that the config
already declares is **rejected**, rather than silently overriding a sweep
dimension.

`server` (`-s`) and `bearer_file` (`-b`) are optional exceptions: pysweep
auto-provisions both (see "Running a sweep"), and they are single-valued, because
one endpoint serves the whole sweep.

**There is no `tokenizer` key, though `benchmark.py` has `-m`.** It is not a knob:
[the benchmark README](../README.md) requires it to be the eRAG LLM model, because
it builds the tokenizer that produces the `input_tokens` / `output_tokens` columns
and pads questions to `client.input_tokens`. Those counts only describe what the
deployment tokenized if they come from that model's own tokenizer — any other one
still yields numbers, just on a basis nobody chose, and tokens/s then compares
against nothing. So the value is fully determined by the model being served, and
the only thing declaring it could express is a mismatch.

pysweep fills it in instead: after each deployment combination converges,
`resolve_tokenizer()` takes the **observed** model — `ServedModel.read()` against
the running pipeline pods — and copies that model's tokenizer files out of one of
its running model-server pods (`fetch_tokenizer()`), from the volume the server
loaded the model from. The cluster records only the served name
(`llama3-8b-awq`), not the HuggingFace repo the model came from, and these are the
exact files the server tokenizes with. The local copy is appended as `-m` for
every load test in that combination's inner loop, resolved once per combination
since the deployment is held still throughout it. Declaring `client.tokenizer` is
an unknown-key error, and `-m` after `--` is refused. If the served model cannot be
read, or its tokenizer cannot be copied, the sweep aborts rather than falling back
to `benchmark.py`'s default (an embedding model's tokenizer).

### `llms.model` — sweeping the served LLM

`llms.model` takes **catalog names** from the deployment's own catalog,
`env/<env>/models-rag.yaml` (the copy of `deployment/models.yaml` that
`app_inference_models` seeded at install time and deploys from; override with
`PYSWEEP_MODEL_CATALOG`). Only `category: llm` entries are accepted; a
HuggingFace repo id is rejected when the config loads.

Per model, `LlmModel.apply()`:

1. undeploys every other catalog LLM that is deployed (the LLM holds the CPU
   budget, so two do not fit side by side; embedding and reranker models stay);
2. runs `./model-manager deploy <name> --cpu <c> --memory <m> --replicas <r> --label erag.intel.com/managed-by=app_inference_models --wait`
   with the size **the installer would give it**. Like `app_inference_models`,
   pysweep probes the nodes' CPU/NUMA/memory topology (the role's
   `probe-node-topology.sh` in a short-lived busybox DaemonSet in `kube-system`,
   once per sweep) and runs `deployment/scripts/calculate_replicas.py` with the
   swept model's catalog `cpu` and `memory` next to the pipeline's embedding and
   reranker models. Those inputs are read from the cluster too: the embedding and
   reranker models from `embedding-usvc-config` / `reranking-usvc-config`, one
   router per `LLMInferenceService` `app_inference_models` owns, EDP from the
   deployment discovery, a vector DB from pods in `vdb`; installer-only settings
   with no trace on the cluster (`inference_auto_size`, the replicas-per-node cap,
   throughput mode, telemetry) take the role's defaults. The LLM gets the
   calculator's replicas (summed over AMX nodes) and CPU per replica, and its
   catalog memory: on GNR that is 4 × 24 CPU for `llama3-8b-awq` and for
   `qwen3-14b`, as in the install;
3. sets `LLM_MODEL_NAME` in the GMConnector's `Llm` step config, which GMC turns
   into a container env var that overrides `llm-usvc-config`, and rolls
   `llm-usvc`. Its init container probes the model, so the pods only become
   Ready once the gateway serves it.

Every run of a swept model records `settings.observed.llms.serving` (replicas,
cpu, memory, image). The preflight logs the size each model will get and
dry-runs `model-manager` with it.

After the sweep, also when it fails, the original model is redeployed with the
sizing it had before (read from its `LLMInferenceService`) and the GMConnector
key is put back as it was. A failed restore is logged with the commands to do it
by hand and makes the sweep exit non-zero.

Not supported, and refused by the preflight from what the cluster shows: GPU nodes, and clusters without the NRI balloons DaemonSet (`kubernetes_cpu_policy: best-effort` or `kubelet-static`; under best-effort
the install also pins vLLM's OpenMP threads per role, which pysweep does not reproduce).

## Iteration order

The two products are **nested**, not merged into one, and both follow a
one-off `pre_bench` phase:

```
pre_bench (once): seed the vector DB, …   # state every run shares
for each deployment combination:      # outer — costs a rollout
    apply / wait / verify  (once)
    tokenizer = observed served model  # -m, derived once per combination
    warm-up (first combination, and after every llms.model change; not recorded)
    for each client combination:      # inner — costs one more load test
        run benchmark.py
        log the run's record as YAML; add it to results.json and the summary CSV
```

Within the deployment product, `deployment_combinations()` sorts K8s-plane knobs first so
they vary slowest (`itertools.product` varies its leftmost dimension slowest);
runtime-API knobs vary faster. Client knobs are innermost by construction — the
nesting puts them there, so the ordering is structural rather than something a
sort key has to keep getting right.

The cost gradient is the reason: a deployment knob reconfigures the running
pipeline (`max_new_tokens` is one API call; a K8s-plane knob is a rollout), while a
concurrency change is free. So each deployment configuration
is established and verified **once**, then held still while every load scenario
runs against it — which is also what makes those results comparable to each other.
The example config's `2 model x 2 max_new_tokens` deployment combinations each
run `6 concurrency x 2 input_tokens` load tests: 48 load tests behind 4 applies
(two of them model swaps), not 48.

## Running a sweep

`pysweep_bench.py` runs the ChatQNA benchmark once per (deployment, client)
combination pair. For each deployment combination it applies the declared
properties, waits for convergence, verifies the **observed** state, records the
snapshot of what was tested, then reuses `benchmark.py` unchanged to run one load
test per client combination.

There are two separate configs:

| Flag | File | Declares |
|---|---|---|
| `--sweep` (required) | `configs/sweep.yaml` | **What to vary** — the knobs and their values; expands into combinations. |
| `--config` (optional) | `configs/general.yaml` | **How to run** — harness behaviour; never expands into combinations. |
| `--domain` (optional) | — | The deployment's domain; default: read from the cluster. Set it when this machine resolves the cluster under another name (split DNS). |
| `--edp` / `--no-edp` (optional) | — | Whether EDP is deployed; default: read from the cluster. |

`--summaries` (optional, default `./results`) is the **directory** a sweep writes
into — see "Where the results go" below. It is cleared of the previous sweep's
artifacts before this one starts.

**No preparation steps are required.** A sweep needs only `--sweep` — the load
parameters are declared in it, so nothing after `--` is necessary:

```bash
PYTHONPATH=src python -m tests.e2e.benchmarks.chatqna.pysweep.pysweep_bench \
    --sweep src/tests/e2e/benchmarks/chatqna/pysweep/configs/sweep.yaml \
    --config src/tests/e2e/benchmarks/chatqna/pysweep/configs/general.yaml
```

Run it from anywhere — the repo root above, or any other directory. Paths *inside*
a sweep config are resolved against `pysweep_bench.py`'s directory rather than the
working directory, so a config means the same thing regardless of where it is
launched from. `--sweep` / `--config` / `--summaries` are ordinary command-line
paths and behave normally (relative to the CWD).

Arguments after `--` are still forwarded to `benchmark.py`, but a flag the sweep
config already declares raises a `SweepError` before anything is applied, and `-m`
is refused outright (it is derived from the served model). `-s` / `-b` are the
usable case: passing them bypasses auto-provisioning when the config leaves them
out.

pysweep provisions the things the raw `benchmark.py` makes you prepare by hand:

| Previously manual | Now |
|---|---|
| Look up the ChatQNA URL and pass `-s` | With no `-s`, targets `https://<domain>/api/v1/chatqna`, the domain read from the cluster's `keycloak.<domain>` HTTPRoute, or `--domain` when this machine reaches the cluster under another name. |
| Find the users' passwords in `default_credentials.txt` on the install host | Read from the Secret `keycloak/chattool-credentials` the Keycloak configurator writes; the preflight mints one token, so a wrong password or a pending required action fails before anything is applied. |
| Generate a UAT and pass `-b uat.txt`, or every worker logs `no bearer, quitting` | With no `-b`, mints one distinct Keycloak user token per worker (for the widest concurrency in the sweep) into a temporary bearer file. The tokens are re-minted before every run, and for the duration of the sweep the UI client's access-token lifespan is set to 1h (`SWEEP_TOKEN_LIFESPAN_S`, an arbitrary value that only has to outlast one run; the realm default of 5 min does not), then restored. A supplied `-b` is never re-minted, so its tokens must outlive the whole sweep. |
| Results of each combination overwrote one another (same timestamped CSV) | Each run writes `per_case_results/bench_<knob>-<value>_..._<clientknob>-<value>.result.csv`. |
| Knobs the sweep changed stayed changed afterwards | The runtime knobs (`llms.max_new_tokens`, …) are read before the first combination and set back after the sweep, also when it fails; a failed restore makes the sweep exit non-zero. |
| Per-request CSVs had no header | `per_case_results/*.csv` start with `input_tokens,output_tokens,ttft_s,e2e_s,error,status_code`. `benchmark.py` itself still writes none, since the Jenkins benchmark parsing reads its files by position. |
| An unreachable endpoint still exited `0` with an empty CSV | A run that records **zero** result rows is reported as a failure (non-zero exit). |
| Load parameters lived only in whatever shell command produced the CSV | Declared in `--sweep` and logged per run alongside the observed deployment state. |
| Comparing runs meant `parse.py` over a directory of headerless CSVs, with the configuration recoverable only from filenames | One `results.json` with a record per run (settings, KPIs, the commit that produced it), and the same records as dotted-column rows in `benchmark_summary_results.csv`. |
| `-m` had to be kept in step with the served model by hand, and defaulted to an embedding model's tokenizer if forgotten | Derived per combination from the model the LLM engine is observed to serve, so token counts always come from that model's tokenizer. |

Supplying `-s` / `-b` (on the command line or as `client.server` /
`client.bearer_file`) disables the matching auto-provisioning.

Result filenames carry the knobs that **vary** in this sweep, not every declared
knob: naming them all can overflow the 255-byte filename limit once an HF repo id
and a question-file path are in there. The full configuration of each run — the
observed deployment snapshot, the resolved tokenizer, and the load parameters — is
logged instead.

### Where the results go (`--summaries`)

Everything a sweep writes goes under one directory, `--summaries` (default
`./results`, relative to the CWD):

```
results/
  results.json                     # the sweep document: commit, date, one record per run
  benchmark_summary_results.csv    # the same records, one dotted-column row per run
  per_case_results/                # one per-request CSV per run
    bench_max_new_tokens-128_concurrency-1_input_tokens-128.result.csv
    ...
```

The directory is created if missing. **The previous sweep's outputs in it are
deleted before this one starts** (both summary files, and everything in
`per_case_results/`), after the config is validated and the preflight has passed.
Nothing else in the directory is touched. Both summary files are rewritten after
every run, so an interrupted sweep still leaves valid files for the runs it
finished.

### The results

`results.json`:

```json
{
  "schema_version": 3,
  "date": "2026-11-26T09:02:11Z",
  "metadata": {
    "commit_info": {
      "sha": "9022de7e…",
      "datetime": "2026-11-25T18:02:44+01:00",
      "author": "Kurzacz, Kamil",
      "description": "refactor(benchmarks): …",
      "branch": "kkurzacz/pysweep-core"
    },
    "hardware": {
      "nodes": ["localhost"],
      "cpu": {"vendor": "Intel", "model": "Intel(R) Xeon(R) Platinum 8468H", "family": "SPR", "model_id": 143,
              "sockets": 2, "cores": 96, "threads": 192, "numa_nodes": 2, "amx": true},
      "memory_gib": 2011,
      "os": "Ubuntu 24.10",
      "kernel": "6.11.0-29-generic",
      "kubernetes": "v1.35.4"
    }
  },
  "runs": [ { "run": {…}, "settings": {…}, "results": {…} } ]
}
```

`date` is when the sweep started (UTC). `metadata` describes where the results
come from, not the benchmark itself, and is collected in the preflight when
`metadata: true` in `general.yaml` (the default); every part is then mandatory.
`commit_info` is the committed `HEAD` of the checkout pysweep runs from
(uncommitted changes are not recorded). `hardware` is the node(s) running the
served model's model-server pods: CPU facts from Node Feature Discovery and
`/proc/cpuinfo` in a model-server pod, memory and OS from the node object. Only
SPR and GNR are recognized; any other CPU fails the preflight with the values it
found. With `metadata: false` the document has no `metadata` key.

Each record, also logged as YAML when its run finishes:

```yaml
run:
    index: '1.2'                      # deployment combination . client combination
    started_at: '2026-11-26T09:14:03Z'
    finished_at: '2026-11-26T09:29:05Z'
    exit_code: 0
    result_file: per_case_results/bench_max_new_tokens-128_concurrency-16.result.csv
settings:
    requested:                        # this run's combination, as declared
        edp:
            vector_db:
                num_vectors: 50000
        llms:
            max_new_tokens: 128
        client:
            concurrency: 16
            duration: 15m
            ...
    observed:                         # read back; the same paths as requested
        edp:
            vector_db:
                num_vectors: 99760
        llms:
            max_new_tokens: 128
        client:                       # as requested, plus the derived tokenizer (-m)
            concurrency: 16
            duration: 15m
            ...
            tokenizer: llama3-8b-awq@sha256:f282f2ccbd63   # served model @ digest of its tokenizer files
results:
    requests: {ok: 1893}
    ttft_s: {mean: 1.45, p50: 1.38, p90: 2.31, p99: 3.02}
    tpot_s: {mean: 0.069, p50: 0.068, p90: 0.081, p99: 0.094}
    e2e_s: {mean: 5.82, p50: 5.71, p90: 7.4, p99: 9.12}
    input_tokens: {mean: 128}
    output_tokens: {mean: 61, total: 115473}
    throughput: {requests_per_s: 2.1, output_tokens_per_s: 128.3}
```

| Result | Meaning |
|---|---|
| `requests.ok` | Successful requests the statistics are over (`benchmark.py` records only those, after warmup). |
| `ttft_s` | Time to first token: request sent to first streamed chunk, so it includes the whole pipeline and any queueing. |
| `tpot_s` | Time per output token: `(e2e - ttft) / (output_tokens - 1)`. The first token is excluded from both sides; `parse.py` divides by `output_tokens`. |
| `e2e_s` | Request sent to the end of the stream. |
| `input_tokens`, `output_tokens` | Counted client-side with the run's tokenizer; input is the question only, not the full prompt. |
| `throughput` | Requests (and their output tokens) completed within the run's window, divided by the declared `client.duration`. `benchmark.py` measures over exactly that window: users start sending at its start and stop at its end, and requests still in flight then are waited for but not recorded. A run's wall time is longer (process start, tokenizer load, that wait), so dividing by it would be wrong. The first `client.warmup_requests` per user use window time but are not counted, so the value is slightly low, never high. |

Percentiles are linearly interpolated (numpy's default), like `parse.py`.

`benchmark_summary_results.csv` has one row per run: `date`, `metadata.*` (lists joined with `;`), then
every field of the record as a dotted column (`run.index`,
`settings.requested.llms.max_new_tokens`, `settings.observed.llms.max_new_tokens`,
`settings.requested.client.concurrency`,
`results.ttft_s.p90`, …). Missing values are blank.

### Run config (`--config`)

Validated by `config.load_run_config()`, with the same strictness as the sweep
config. Omitting `--config` uses the defaults; the keys are listed in
[`configs/README.md`](./configs/README.md).

`benchmark.py`'s own output (its per-worker log lines and parsed-args dump) is
always shown — it is the benchmark's primary output and pysweep does not filter
it.

A deployment combination whose observed state does not match the desired value
aborts with a `SweepError` rather than benchmarking the wrong configuration —
including all the client combinations that would have run under it. The
fingerprint transport is chosen by `PYSWEEP_FINGERPRINT_TRANSPORT` (see below).

### What still has to be true

These are environment facts, not steps to run:

- **A kubeconfig** the process can find (`~/.kube/config` or `KUBECONFIG`), with
  the RBAC in `REQUIRED_ACCESS`. The deployment's settings (domain, EDP, user
  credentials) are read from the cluster it points at, not from `env/` files, so a
  copied, edited or stale `env/` directory cannot mislabel the results.
- **`PYTHONPATH=src`** so the `tests.e2e...` absolute imports resolve.
- **`transformers`**, to load the tokenizer pysweep copies from the model server
  (see above). Nothing is downloaded from HuggingFace, so gated models need no
  `HF_TOKEN`.
- Running **off-cluster** additionally needs the `no_proxy` / kubeconfig
  `server:` handling described under "Environment gotchas".

### Preflight checks

Preconditions that the schema cannot express are checked by `preflight_check()`, which
raises `PreflightError` (a `SweepError`) naming the knob, the declared value, and
the path or catalog it was checked against. It runs **once**, before any property
is applied, any rollout triggered, or any port-forward opened: a fault that would
doom every run is then reported while stopping costs nothing. Without it, a
mistyped corpus path surfaces only after the first deployment combination has
been applied.

Once is enough because every check is about the config and its environment, not
about a run: nothing the sweep does between two load tests can change the answer.

Each check is its own named function, called from `preflight_check()`, so what is being
asserted is named rather than inlined and a new precondition has one place to go.
In increasing cost order:

| Check | What it asserts |
|---|---|
| `deployment_verify()` | The domain and the EDP state can be read from the cluster (or are given with `--domain` / `--edp`). |
| `credentials_verify()` | Without `-b`: the users' credentials can be read from the Secret and Keycloak issues a token for them. A pending required action (`UPDATE_PASSWORD`, "Account is not fully set up") is named in the error. |
| `question_file_verify()` | Every declared `client.question_file` (the knob is sweepable, so a config may name several) resolves to a readable file. A stat per corpus. |
| `llm_model_verify()` | With `llms.model` declared: each name is a `category: llm` entry of the env's `models-rag.yaml` with a `model_id` and a `runtimes.<runtime>.versions` image; `./model-manager deploy <name> --dry-run` renders it; its HuggingFace tokenizer loads (catches gated repos without access) and the chat template vLLM will use (the catalog's `chat_template`, else the tokenizer's) renders the pipeline's system + user messages (Mistral-7B-Instruct-v0.3's own template rejects a system role, so every request would return 400); the cluster is CPU, not `best-effort`, and has no legacy `vllm-config` ConfigMap (GMC would let it override the model). All problems are reported together. |
| `metadata_verify()` | With `metadata: true`: the checkout pysweep runs from is a git repository with a commit on a branch (not a detached `HEAD`; a synced copy needs a readable `.git`), and the node serving the model has Node Feature Discovery labels, readable `/proc/cpuinfo` and an SPR or GNR CPU. |

## Requirements

Use the validation suite's requirements — no separate set:

```
src/tests/e2e/validation/requirements.txt
```

Key pins pysweep relies on: `kr8s==0.20.15` (Kubernetes client + port-forward),
`pydantic==2.13.4` (config validation), `requests==2.33.1`, `pytest==9.0.3`,
`allure-pytest==2.15.3`.

## Running the tests

pysweep's tests run **as part of the e2e validation suite**, the normal way:

```bash
cd src/tests
tox -e e2e -- -k pysweep
```

`-k pysweep` selects just the pysweep tests; drop it to run the whole suite. The
shared conftest's two options both default to a co-located deployment
(`--build-config-dir`, default `../../../../env/local`, from which it reads
`global_config.yaml`, `config.chatbot.yaml` and `config.inference.yaml` — they also
drive the `fingerprint.enabled` skip — and
`--credentials-file`), so on the deployment host no flags are needed. Elsewhere:

```bash
tox -e e2e -- -k pysweep \
  --build-config-dir=<path>/env/local \
  --credentials-file=<path>/default_credentials.txt
```

The unit tests — every `*_unit.py` module, which is the majority of them — need
neither a cluster nor a deployment config, and have their own environment:

```bash
cd src
tox -e pysweep_unit_tests
```

It runs only the `*_unit.py` modules, with `--confcutdir` so pytest doesn't load
`tests/e2e/conftest.py`, whose session fixtures need a deployment.

Without tox (venv with the requirements installed, from the repo root):

```bash
PYTHONPATH=src python -m pytest \
  --build-config-dir=<path>/env/local \
  --credentials-file=<path>/default_credentials.txt \
  src/tests/e2e/validation/pysweep
```

## Environment gotchas

Running against a remote cluster **from a local machine** (no SSH per run):

- **Kubeconfig / `KUBECONFIG`.** Point at a kubeconfig whose `server:` is the
  node's routable API endpoint, not `127.0.0.1`. On the benchmark cluster the
  node IP `10.211.187.170:6443` is directly routable and its serving cert SANs
  include that IP, so no SSH tunnel is needed — just rewrite the server URL.
- **`no_proxy` needs the ERAG domain too** when the corporate proxy is set, including
  on the cluster node itself: the load test and the Keycloak token requests go to
  `https://<base_domain_name>` and its `keycloak.` subdomain, and the proxy answers
  those with `504`. Add `solutions.ai,.solutions.ai` (your `base_domain_name`) to
  `no_proxy` / `NO_PROXY`.
- **`no_proxy` needs the literal IP.** The corporate proxy
  (`proxy-dmz.intel.com:912`) intercepts cluster traffic, and `httpx`/`kr8s` do
  **not** honour a CIDR in `no_proxy` (`10.211.0.0/16` is ignored). Add the
  literal node IP: `export no_proxy="$no_proxy,10.211.187.170"` (and
  `NO_PROXY` likewise). Without this you get `403`s from the proxy.
- **`PYTHONPATH=src`** so the absolute imports (`tests.e2e...`) resolve, matching
  the rest of the suite.
- **`ERAG_DOMAIN_NAME`** (default `erag.com`) is used by the token provider /
  ingress transport.

### Fingerprint API transport

The `fingerprint_client` fixture prefers the suite's ingress-based
`FingerprintApiHelper`. On deployments where the `system_fingerprint` API has
**no ingress route** (the benchmark cluster returns `404` on `erag.com`), it
automatically falls back to a **kr8s port-forward** to `fingerprint-svc:6012` in
the `fingerprint` namespace. Pod-locally the gateway's auth is bypassed, so the
port-forward path sends no token. If neither path reaches the API the test skips.
