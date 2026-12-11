# Performance

Recommendations for optimizing Intel® Chatbot Toolkit deployment performance.

## LLM Model Selection

To change the LLM model, edit `inference_models` in `env/<name>/config.chatbot.yaml` before deploying the pipeline. Each entry maps to a model in `env/<name>/models-rag.yaml` (or `models.yaml`).

```yaml
inference_models:
  - name: llama3-8b-awq
    role: llm
  - name: nomic-embed
    role: embedding
  - name: bge-reranker-v2-m3
    role: reranking
```

Redeploy the model with `./model-manager deploy <name> --wait` (from the Toolkit Manager repo root).

## Vector Database Selection

Intel® Chatbot Toolkit supports the following vector database backends:

| Backend | Use case | Scale |
|---------|----------|-------|
| `redis-cluster` | Multi-node cluster for production | 1M+ vectors |
| `mssql` | Microsoft SQL Server 2025 Express Edition | SQL-based vector operations |
| `milvus` | Standalone Milvus with embedded etcd and local storage | Purpose-built vector search |

Set via `vector_databases_vector_store` in `env/<name>/config.chatbot.yaml`:

```yaml
vector_databases_enabled: true
vector_databases_namespace: vdb
vector_databases_vector_store: milvus   # milvus | redis-cluster | mssql
```

Per-store Helm payloads live under the `vector_databases_stores` key (nested, because the chart consumes them shaped that way); everything else in `config.chatbot.yaml` is flat.

Selecting `mssql` requires accepting the Microsoft SQL Server EULA during deployment. Role-based access control (RBAC) for vector databases is not supported when using `mssql`.

## Redis Vector Database Performance

Starting with Redis 8.2, use `SVS-VAMANA` as the recommended vector index backend for Intel® Chatbot Toolkit deployments, especially for medium/large datasets. It is optimized for better memory efficiency and query throughput while maintaining high recall.

These are Helm values, not Ansible variables, so set them in `deployment/components/edp/values.yaml` under `ingestion.config`:

```yaml
ingestion:
  config:
    vector_algorithm: "SVS-VAMANA"     # FLAT | HNSW | SVS-VAMANA (default FLAT)
    vector_datatype: "FLOAT32"
    vector_distance_metric: "COSINE"
```

If your priority is faster index build time or compatibility with existing tuning profiles, `HNSW` remains a valid alternative.

The three supported vector algorithms:
- **`FLAT`** - brute-force exact search, no index build time, best for small datasets (default)
- **`HNSW`** - approximate nearest neighbor with fast index builds, good general-purpose choice
- **`SVS-VAMANA`** - Intel-optimized approximate search with better memory efficiency and query throughput, recommended for medium/large datasets

**Critical:** The retriever and ingestion services **must** use the same `vector_algorithm` and matching parameters. These settings are automatically propagated to the retriever from `edp.ingestion.config` in `config.chatbot.yaml`. If they mismatch, each service will create a separate index in Redis and queries will return no results. After changing the algorithm, re-upload all files so data is re-indexed with the new algorithm.

### Verifying the Redis Vector Index

After deploying or changing the vector algorithm, verify that a **single** index exists in Redis. Two indexes indicate a mismatch between the retriever and ingestion `vector_algorithm` settings.

To check, exec into one of the Redis cluster pods:

```bash
kubectl exec -it <redis-cluster-pod> -c redis -- redis-cli -a <redis-password> FT._LIST
```

This should return **exactly one** index name. If you see two indexes, the retriever and ingestion are using different algorithms.

The index name encodes the configuration: `<model>_<algorithm>_<datatype>_<metric>_<dims>_index` (e.g., `nomic-ai/nomic-embed-text-v1_svs-vamana_float32_cosine_768_index`). Compare the algorithm in each index name to identify which service created it. Fix the configuration so both use the same `vector_algorithm`, redeploy, and re-upload your files.

To inspect index details (algorithm, vector dimensions, number of documents):

```bash
kubectl exec -it <redis-cluster-pod> -c redis -- redis-cli -a <redis-password> FT.INFO <index_name>
```

Look for the `algorithm` field in the output to confirm it matches your configured `vector_algorithm`.

### SVS-VAMANA with LeanVec4x8 Compression

The default Redis 8.2.2 image supports SVS-VAMANA with basic 8-bit quantization only. To use `LeanVec4x8` compression (recommended for better memory efficiency), build a custom Redis image with Intel SVS optimizations enabled.

1. Build the custom image using the Dockerfile in `src/comps/vectorstores/impl/redis/redis-svs-vamana/`:

```bash
cd src/comps/vectorstores/impl/redis/redis-svs-vamana
docker build -t <registry>/erag/redis:8.2.2-svs .
docker push <registry>/erag/redis:8.2.2-svs
```

2. Configure the custom image and SVS-VAMANA with LeanVec4x8 compression in `env/<name>/config.chatbot.yaml`:

```yaml
vector_databases_stores:
  redis-cluster:
    image:
      repository: <registry>/erag/redis
      tag: "8.2.2-svs"
```

The index algorithm itself is a Helm value, not an Ansible variable. Set `ingestion.config.vector_algorithm` to `SVS-VAMANA` in `deployment/components/edp/values.yaml` (it accepts `FLAT`, `HNSW`, or `SVS-VAMANA`; the default is `FLAT`).

For detailed trade-offs and parameter tuning see Redis documentation:
- Vector indexes overview: https://redis.io/docs/latest/develop/ai/search-and-query/vectors/
- SVS-VAMANA reference and parameters: https://redis.io/docs/latest/develop/ai/search-and-query/vectors/#svs-vamana-index
- SVS compression and tuning options: https://redis.io/docs/latest/develop/ai/search-and-query/vectors/svs-compression/
- SVS-VAMANA perf comparison: https://redis.io/blog/tech-dive-comprehensive-compression-leveraging-quantization-and-dimensionality-reduction/

Changing index settings can require additional RAM and storage for the vector database, since new indexes may be created before old ones are removed. This operation might be time-consuming for large datasets.

Ensure the Redis instances have enough resources assigned, both from compute and storage. Set this in `env/<name>/config.chatbot.yaml`. The top-level keys are flat; only the per-store payload under `vector_databases_stores` is nested, because the chart consumes it shaped that way:

```yaml
vector_databases_enabled: true
vector_databases_namespace: vdb
vector_databases_vector_store: redis-cluster
vector_databases_stores:
  redis-cluster:
    persistence:
      size: "30Gi"
    resources:
      requests:
        cpu: 8
        memory: 16Gi
      limits:
        cpu: 16
        memory: 128Gi
```

> [!IMPORTANT]
> Overriding `vector_databases_stores` replaces the whole dict, because `-e @file` shallow-merges. Copy the store's block from `deployment/roles/app_vector_databases/defaults/main.yaml` and edit it, rather than supplying only the keys you want to change.

In case of `redis-cluster`, all above settings are applied for each cluster node.

## Milvus Vector Database Performance

### SVS-VAMANA with LeanVec4x8 Compression

Milvus v3.0.7 enables Intel Scalable Vector Search (SVS) by default in Linux x86-64 builds. See the [Milvus 3.0.7 release notes](https://milvus.io/docs/release_notes.md#v307).

Milvus supports SVS-VAMANA through its `FAISS` index interface. The connector defaults to the `SVSVamana64,LeanVec4x8` factory string. The ingestion and retriever images must contain the Milvus connector with SVS support.

### Enable SVS-VAMANA

1. Configure the Milvus backend and ingestion in `env/<name>/config.chatbot.yaml` (for example, `env/local/config.chatbot.yaml`):

    ```yaml
    vector_databases_enabled: true
    vector_databases_vector_store: milvus
    edp_ingestion_config:
      vector_algorithm: "SVS-VAMANA"
      vector_svs_compression: "LeanVec4x8"
    ```

    The ingestion Helm defaults are in `deployment/components/edp/values.yaml` under `ingestion.config`; values in `edp_ingestion_config` override them for the environment.

2. Configure the retriever separately. In `deployment/roles/app_pipeline/templates/values.yaml.j2`, add the same settings under the existing `images.retriever-usvc.envs`:

    ```yaml
    VECTOR_ALGORITHM: "SVS-VAMANA"
    VECTOR_SVS_COMPRESSION: "LeanVec4x8"
    ```

    For reference, the retriever-usvc section should look as follows (the two lines to be added are highlighted with comments):

    ```jinja
    retriever-usvc:
      envs:
          EMBEDDING_MODEL_NAME: *embedding_model_name
          METADATA_LANGUAGE: "{{ resolved_language }}"
    {% if vector_databases_enabled %}
          VECTOR_STORE: {{ vector_databases_vector_store }}
          VECTOR_DATATYPE: {{ vector_databases_vector_datatype }}
          VECTOR_DIMS: {{ vector_databases_vector_dims }}
          VECTOR_ALGORITHM: "SVS-VAMANA" # Add this line
          VECTOR_SVS_COMPRESSION: "LeanVec4x8" # Add this line
    {% endif %}
    ```
    Ingestion settings are not automatically propagated to the retriever. Set any overridden `VECTOR_SVS_*` parameters on both services so they use matching settings.

3. Redeploy from the Toolkit Manager repository root:

    ```bash
    ./toolkit_manager.sh install chatbot --env <name>
    ```

The connector reuses existing collections and does not change their indexes when these settings change. To switch an existing deployment, use a new collection or rebuild its index using Milvus tooling, then re-ingest documents as needed. Back up existing data before changing or removing an index.

For the full procedure (new collection, uploading documents, waiting for the graph build, sizing), see [Deploying Milvus with SVS-VAMANA](../deployment/milvus-svs.md).

### SVS Parameters

Set these environment variables on both services when overriding the defaults:

| Environment variable | Default | Purpose |
|----------------------|---------|---------|
| `VECTOR_SVS_GRAPH_MAX_DEGREE` | `64` | Maximum graph degree in the FAISS factory string |
| `VECTOR_SVS_CONSTRUCTION_WINDOW_SIZE` | `200` | Build-time search window; must be at least the graph degree |
| `VECTOR_SVS_COMPRESSION` | `LeanVec4x8` | Milvus SVS storage or compression option |
| `VECTOR_SVS_SEARCH_WINDOW_SIZE` | `100` | Search window; increasing it can improve recall at the cost of latency |
| `VECTOR_SVS_SEARCH_BUFFER_CAPACITY` | `110` | Search buffer capacity; must be at least the search window and requested `k` |

For ingestion, set these as lowercase keys under `edp_ingestion_config` (for example, `vector_svs_search_window_size`); for the retriever, use the uppercase environment variable names above.

See the [Milvus SVS-VAMANA guide](https://milvus.io/docs/search_with_svs_vamana.md) for parameter details and [SVS in Milvus: Reshaping the Recall-Memory-Speed Trade-off](https://milvus.io/blog/blog-svs-in-milvus-reshaping-the-recallmemoryspeed-trade-off.md) for performance comparisons.

## Model Server Scaling

Model servers (LLM, embedding, reranking) are deployed by **Intel® Inference Toolkit** via `model-manager`, not in the chatbot namespace. Their sizing is set in the model catalog (`env/<name>/models-rag.yaml` or `models.yaml`), not in pipeline resource files.

**Automatic Configuration** (default): With `inference_auto_size: true`, the installer probes the topology of every node (physical cores, NUMA nodes, memory) and overrides the catalog `cpu`, `memory`, and `replicas` values with NUMA-aware ones. Manual configuration is only required when `inference_auto_size: false` is set in `env/<name>/config.chatbot.yaml`.

**Manual Configuration:**

Edit the model entry in the catalog (`env/<name>/models-rag.yaml`), then redeploy with `./model-manager deploy <name> --wait`.

- For machines with ≤64 physical cores per socket: use 1 replica per socket
- For machines with >64 physical cores per socket (e.g., 96 or 128): use 2 replicas per socket

```yaml
# Example for a 2-socket system with ≤64 cores per socket
models:
  - name: llama3-8b-awq
    model_id: casperhansen/llama-3-8b-instruct-awq
    category: llm
    cpu: 32
    memory: 64Gi
    replicas: 2  # 1 replica per socket × 2 sockets
```

If your machine has less than 32 physical cores per NUMA node, reduce the number of CPU cores per replica so that a replica still fits within a single NUMA node:

```yaml
# Example for system with only 24 cores per NUMA node
models:
  - name: llama3-8b-awq
    model_id: casperhansen/llama-3-8b-instruct-awq
    category: llm
    cpu: 24
    memory: 64Gi
    replicas: 1
```

`inference_throughput_mode: true` (the default) favors more replicas at a lower per-replica core count, while `false` favors one large replica per NUMA node. It applies only when automatic sizing is enabled.

**Performance Tip**: Consider enabling Sub-NUMA Clustering (SNC) in BIOS for better inference performance. This helps optimize memory access patterns across NUMA nodes.

## Pipeline Microservice Scaling

When running more than one vLLM instance and the system is accessed by 64+ concurrent users, use at least 2 replicas of `llm-usvc`.

Per-step CPU/memory/replica/HPA settings live in `deployment/pipelines/_shared/steps/<id>.yaml.j2` under a `resources:` block keyed `<name>-usvc`. These are aggregated by `deployment/scripts/compose_pipeline.py` when the pipeline is deployed.

To override a step's resources for your environment, add an override in `env/<name>/config.chatbot.yaml`:

```yaml
# Example: override llm-usvc resources
llm_usvc:
  replicas: 2
  resources:
    requests:
      cpu: 1
      memory: 2Gi
    limits:
      cpu: 4
      memory: 6Gi
```

See `deployment/scripts/calculate_replicas.py` for the replica calculation logic.

## Runtime Parameter Tuning

Adjust microservice parameters (e.g., `top_k` for reranker, `k` for retriever, `max_new_tokens` for LLM) using one of these methods:

1. **Using the Admin Panel UI:**
   - Navigate to the **Admin Panel** section in the UI and open the **Control Plane** tab.
   - From the pipeline graph, select a service (e.g., LLM, reranker, retriever) to view and edit its parameters in the right-hand pane.
   - For detailed, step-by-step instructions with screenshots, see the **Control Plane** section of the user guide for your app:
     - [AudioQnA User Guide](../Intel_Chatbot_Toolkit_AudioQnA_User_Guide.pdf)
     - [ChatQnA User Guide](../Intel_Chatbot_Toolkit_ChatQnA_User_Guide.pdf)
     - [DocSum User Guide](../Intel_Chatbot_Toolkit_DocSum_User_Guide.pdf)

2. **Using Configuration Scripts:**
   - See [benchmark helpers](../../src/tests/e2e/benchmarks/chatqna/README.md) for test and configuration scripts.

Only parameters that don't require a microservice restart can be adjusted at runtime.

## Horizontal Pod Autoscaling

Enable HPA to allow the system to dynamically scale required resources in the cluster. HPA can be enabled in `env/<name>/config.chatbot.yaml`:

```yaml
hpa_enabled: true
```

The HPAs scale on Prometheus metrics, so telemetry must be installed. The `app_hpa` component adds this toolkit's custom-metric rules (`deployment/components/hpa/prometheus_adapter.yaml`) to the platform's `prometheus-adapter`, which serves them on the custom metrics API:

```bash
kubectl get --raw /apis/custom.metrics.k8s.io/v1beta1 | jq
```

| HPA | Scales | Metric |
|-----|--------|--------|
| `in-guard` | `input-scan-svc-deployment` | `http_request_duration_seconds_avg_input_scan` |
| `out-guard` | `output-scan-svc-deployment` | `http_request_duration_seconds_avg_output_scan` |
| EDP text extractor | text extractor deployment | `edp_backend_files_to_upload`, `edp_backend_files_active` |
| Pipeline router (off by default, `router.hpa.enabled` in the GMC chart) | router deployment | CPU utilization, target 80% |

Each HPA has a `metrics` section (the metric and the target above which it scales up) and a `behavior` section (how fast it scales up and down). For example, the text extractor:

```yaml
metrics:
- type: Object
  object:
    metric:
      name: edp_backend_files_to_upload
    describedObject:
      apiVersion: v1
      kind: Service
      name: edp-backend
    target:
      type: Value
      value: 2      # scale up when the measured value is above this
behavior:
  scaleDown:
    stabilizationWindowSeconds: 60
    policies:
    - type: Percent
      value: 25
      periodSeconds: 15
    - type: Pods
      value: 1
      periodSeconds: 15
  scaleUp:
    selectPolicy: Max
    stabilizationWindowSeconds: 0
    policies:
    - type: Pods
      value: 1
      periodSeconds: 15
```

Watch all HPAs: `kubectl get hpa -A -w`. The **HPA** dashboard shows replica counts and scaling metrics ([Telemetry](telemetry.md)). How HPA works: [Kubernetes autoscaling](https://kubernetes.io/docs/tasks/run-application/horizontal-pod-autoscale/).

## CPU Pinning (NRI Balloons)

CPU pinning for inference pods (vLLM, embedding, reranking) is crucial for performance and is controlled by the **platform**, not this toolkit.

Set `kubernetes_cpu_policy` in `env/<name>/global_config.yaml` (platform config, not chatbot config):

```yaml
kubernetes_cpu_policy: nri-balloons  # Options: nri-balloons | kubelet-static | best-effort
```

`nri-balloons` (default) provides NUMA-aware pinning via the NRI plugin. The installer generates per-node `BalloonsPolicy` CRs based on the topology.

For configuration details see [NRI CPU Balloons](https://github.com/intel/toolkit-manager/blob/main/docs/configuration/nri-cpu-balloons.md) in Toolkit Manager docs.

## Monitoring and Validation

After making performance tuning changes, monitor system performance using:
- The built-in Grafana dashboards (see [Telemetry](telemetry.md))
- Load testing with sample queries (see `deployment/scripts/test_connection.sh`)
- Memory and CPU utilization metrics

This will help validate that your changes have had the desired effect.
