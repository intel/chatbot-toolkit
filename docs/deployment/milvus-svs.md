# Deploying Milvus with SVS-VAMANA (LeanVec4x8)

This guide deploys the Chatbot Toolkit with Milvus using the Intel Scalable Vector Search (SVS) VAMANA graph index with LeanVec4x8 compression instead of the default FLAT index, uploads documents, and waits until the graph index is built before benchmarking.

For the parameter reference, see [Milvus Vector Database Performance](../configuration/performance.md#milvus-vector-database-performance).

## Prerequisites

- Milvus v3.0.7 or later (`milvusdb/milvus:v3.0.7`). SVS ships in the Linux x86-64 builds and is exposed through the `FAISS` index type.
- Ingestion and retriever images that contain the Milvus connector with SVS support (`src/comps/vectorstores/utils/connectors/connector_milvus.py`).
- Enough Milvus PVC space: about 18–19 GB for 1M 768-dim vectors while segments are compacted (see [Sizing](#sizing)). The default 25Gi PVC is enough for 1M vectors.

## 1. Configure ingestion

In `env/<name>/config.chatbot.yaml`:

```yaml
vector_databases_enabled: true
vector_databases_vector_store: milvus
edp_ingestion_config:
  vector_algorithm: "SVS-VAMANA"
  vector_svs_compression: "LeanVec4x8"
  # optional, defaults shown
  vector_svs_graph_max_degree: "64"
  vector_svs_construction_window_size: "200"
  vector_svs_search_window_size: "100"
  vector_svs_search_buffer_capacity: "110"
```

## 2. Configure the retriever

The retriever does not read the ingestion settings. Set the same values under `images.retriever-usvc.envs` in `deployment/roles/app_pipeline/templates/values.yaml.j2`:

```yaml
VECTOR_ALGORITHM: "SVS-VAMANA"
VECTOR_SVS_COMPRESSION: "LeanVec4x8"
```

Any `VECTOR_SVS_*` value overridden for ingestion must be overridden for the retriever as well.

## 3. Use a new collection

The connector reuses an existing collection and never changes its index. A deployment that already holds a FLAT collection (`vdb_<model>_<dims>`, for example `vdb_nomic_embed_768`) keeps searching it with FLAT. Either remove the old collection (back it up first) or point both services at a new one with the `MILVUS_VECTOR_COLLECTION` environment variable, for example `vdb_nomic_embed_768_svs_leanvec4x8`. The Helm values don't expose that variable yet: add it to the ingestion ConfigMap template and to `images.retriever-usvc.envs`, with the same value on both.

## 4. Deploy

From the Toolkit Manager repository root:

```bash
./toolkit_manager.sh install chatbot --env <name>
```

Edit the configuration and redeploy instead of patching the live ConfigMaps or Deployments. The GMC operator reconciles the pipeline and reverts live changes to the retriever.

## 5. Verify the index

Once the first document is ingested, the collection exists. Check its index through the Milvus REST API (port-forward `svc/milvus` in the `vdb` namespace, port 19530; credentials and database name are in the `vector-database-config` Secret in the `chatqna` namespace):

```bash
curl -s -H "Authorization: Bearer $MILVUS_USER:$MILVUS_PASSWORD" \
  http://localhost:19530/v2/vectordb/indexes/describe \
  -d '{"dbName":"'$DB'","collectionName":"vdb_nomic_embed_768_svs_leanvec4x8","indexName":"<from indexes/list>"}'
```

Expect `"indexType":"FAISS"`, `"faiss_index_name":"SVSVamana64,LeanVec4x8"` and `"metricType":"COSINE"`.

## 6. Upload documents

Upload documents as usual (UI, EDP API, or `src/tests/e2e/benchmarks/chatqna/prepare_1M_vectors.sh` for a benchmark dataset). Ingestion speed is the same as with FLAT: the cost is embedding, not insertion. The SVS graph is built asynchronously by Milvus after rows are inserted.

What happens in Milvus:

1. Inserted rows land in growing segments. They are searchable, but by brute force.
2. When a segment is sealed (about 32k rows of 768 dims each in our tests), Milvus builds an SVS graph for it. Each build took 164–187 s on 16 CPUs.
3. Compaction merges small segments and rebuilds their indexes. During compaction `pendingRows` counts some rows twice, so don't use it as a progress measure.

Index building lags behind ingestion. In our 1M-vector run, building finished about 15 minutes after the last insert.

## 7. Wait for the graph before benchmarking

Compare `indexedRows` from `indexes/describe` with the total row count from `entities/query` (`"outputFields":["count(*)"]`; `collections/get_stats` only counts flushed rows):

```bash
curl -s -H "Authorization: Bearer $MILVUS_USER:$MILVUS_PASSWORD" \
  http://localhost:19530/v2/vectordb/entities/query \
  -d '{"dbName":"'$DB'","collectionName":"vdb_nomic_embed_768_svs_leanvec4x8","filter":"","outputFields":["count(*)"]}'
```

The index is complete when `indexedRows` equals `count(*)` (up to the last few rows of a growing segment) and stays there. Results measured before that point mix SVS search with brute-force search over the unindexed segments.

## Sizing

| Resource | Observation (1M × 768-dim vectors) |
|----------|-------------------------------------|
| CPU, graph build | CPU-bound. FAISS/SVS size their thread pool from the CPU affinity (all host CPUs), not from the cgroup limit, so a small limit is heavily throttled (87% of periods throttled at a 16-CPU limit). Give Milvus more CPU while ingesting, or pin it to a matching cpuset. |
| CPU, search | About 0.1 CPU average at 32 concurrent ChatQnA users; no throttling at a 2-CPU limit; 2 and 16 CPUs gave the same latency. |
| Memory | Peak about 10 GiB right after the build (anon about 2.7 GB, RSS about 3.1 GB, the rest page cache). |
| Disk | 16.6 GB at the end of ingestion, 18.4–19.1 GB during compaction, about 8.3 GB once old segments are garbage-collected. |

## Troubleshooting

- **`metricType` rejected on search**: FAISS indexes do not accept `metricType` in search parameters; the SVS connector omits it. A connector without SVS support fails this way against an SVS collection.
- **`k` larger than `search_buffer_capacity`**: the connector rejects it. Raise `VECTOR_SVS_SEARCH_BUFFER_CAPACITY` (it must also be at least `VECTOR_SVS_SEARCH_WINDOW_SIZE`).
- **Retriever back on FLAT, or an empty `vdb_<model>_<dims>` collection appears**: the retriever lost its SVS settings or collection name, often because a live edit was reconciled away. Set them in the configuration and redeploy.
