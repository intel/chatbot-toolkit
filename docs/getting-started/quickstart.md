# Quick Start

[← Docs Index](../README.md)

Toolkit Manager installs and operates Intel® Chatbot Toolkit on the platform. The install target is `chatbot`.

This guide installs Kubernetes, the platform services, the model servers, and the chatbot itself, then leaves you with a working assistant at `https://<base_domain_name>` that you can ingest documents into.

> [!IMPORTANT]
> You clone and work from the **Toolkit Manager** repository, not this one. Every command below runs from its root, and `init chatbot` clones this repository into `ext/` for you.

## Before you begin

Check [Prerequisites](prerequisites.md): Ubuntu 22.04/24.04 or RHEL 8+, passwordless sudo, internet access, minimum 60 cores / 128 GB RAM / 200 GB disk.

If the platform is already installed, skip to [Step 3](#step-3---initialize-the-chatbot).

## Step 1 - Get the code and configure

Run from the Toolkit Manager repo root:

```bash
git clone https://github.com/intel/toolkit-manager.git
cd toolkit-manager
./toolkit_manager.sh configure
```

## Step 2 - Install the platform (optional)

`install chatbot` in Step 4 pulls in the installer targets it depends on (`infrastructure`, `platform`, `inference`), so you can skip straight to [Step 3](#step-3---initialize-the-chatbot).

To stage the platform separately, for example to confirm model serving works before adding the chatbot:

```bash
./toolkit_manager.sh install inference --env local
```

For multi-node or bring-your-own-Kubernetes, see the [Platform Quickstart](https://github.com/intel/toolkit-manager/blob/main/docs/getting-started/quickstart.md).

## Step 3 - Initialize the chatbot

```bash
./toolkit_manager.sh init chatbot --env local
```

Seeds `env/local/config.chatbot.yaml`. Default flavour is `chatqna`. Others:

```bash
./toolkit_manager.sh init chatbot --env local --flavour docsum        # document summarization
./toolkit_manager.sh init chatbot --env local --flavour audioqna      # voice-enabled ChatQnA
./toolkit_manager.sh init chatbot --env local --flavour translation   # language translation
```

Available: `chatqna`, `docsum`, `audioqna`, `translation`, `pl_chatqna`.

> [!NOTE]
> The flavour is chosen at `init` time. Re-running `init chatbot --flavour <other>` on an existing environment is refused so your edits are not overwritten: use a fresh `--env`, or delete `env/<name>/config.chatbot.yaml` to reseed. To change the pipeline **after** installing, edit `pipeline_type` in `config.chatbot.yaml` and re-run `install chatbot` instead. See [Pipelines](../deployment/pipelines.md#switching-pipelines).

## Step 4 - Configure (optional)

Edit `env/local/config.chatbot.yaml` to customize if needed:

```yaml
inference_models:
  - name: llama3-8b-awq
    role: llm
  - name: nomic-embed
    role: embedding
  - name: bge-reranker-v2-m3
    role: reranking
```

For gated models (Llama, Mistral, Gemma):

```bash
export HF_TOKEN="hf_your_token_here"
```

For the limited single-user deployment (32 cores / 64 GB RAM), see [Prerequisites - Deploying on Minimum Hardware](prerequisites.md#deploying-on-minimum-hardware).

## Step 5 - Deploy

```bash
./toolkit_manager.sh install chatbot --env local
```

Installs: model servers, vector database, RAG microservices, EDP pipeline, UI, Keycloak. Takes 15-20 minutes.

## Step 6 - Verify

```bash
export KUBECONFIG=$(pwd)/env/local/kubeconfig.yaml
kubectl get pods -n llm-inference; kubectl get pods -n chatqna; kubectl get pods -n edp
./toolkit_manager.sh status --env local
```

Test the pipeline:

```bash
cd ext/chatbot-toolkit/deployment
./scripts/test_connection.sh       # ChatQnA
./scripts/test_docsum.sh           # DocSum
./scripts/test_translation.sh      # Translation
```

## Step 7 - Access the UI

Ports 80/443 bind on the cluster node via `hostPort`.

**On the cluster node:**

```bash
echo "127.0.0.1 inteltoolkits.ai grafana.inteltoolkits.ai keycloak.inteltoolkits.ai s3.inteltoolkits.ai seaweedfs.inteltoolkits.ai" | sudo tee -a /etc/hosts
```

> [!IMPORTANT]
> Every subdomain must be listed explicitly. Wildcards do not work in `/etc/hosts`, and a missing entry shows up as a connection failure in the browser rather than as an error from the cluster. Replace `inteltoolkits.ai` with your `base_domain_name` if you changed it.

**From another machine:**

```bash
ssh -L 443:localhost:443 user@<cluster-ip>
```

Then add the same line to your local `/etc/hosts`.

**URLs:**

- RAG UI: `https://inteltoolkits.ai`
- Keycloak: `https://keycloak.inteltoolkits.ai`
- Grafana: `https://grafana.inteltoolkits.ai`

**Credentials:** `env/local/logs/rag/default_credentials.txt` for the UI accounts and `default_credentials.yaml` for the services (one-time passwords; change after first login).

**Grafana:** click **Sign in with Keycloak** and sign in as `platform-admin` (realm `platform`). Its temporary password, which must be changed at first login, is in a Secret:

```bash
kubectl -n keycloak get secret platform-bootstrap-admin -o jsonpath='{.data.value}' | base64 -d; echo
```

The local `admin` signs in on the same login form; see [Telemetry](../configuration/telemetry.md#login).

## Next steps

- [Install RAG Guide](../deployment/install-rag.md) - full deployment options and troubleshooting
- [Pipeline Configuration](../deployment/pipelines.md) - switch pipelines and variants
- [Configuration Reference](../configuration/configuration.md) - model selection, multi-node, external endpoints
- [Data Ingestion](../deployment/install-rag.md#data-ingestion-ui-and-telemetry) - add documents
- [Teardown](../deployment/install-rag.md#remove-the-installation) - clean removal

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Pods stuck pending | `kubectl describe pod <name> -n <namespace>`. For minimum hardware, verify [tuning steps](prerequisites.md#deploying-on-minimum-hardware). |
| Models not deploying | Gated models need `export HF_TOKEN="hf_..."` before install. |
| Connection test fails | Wait for all pods `Running` in the pipeline namespace. |
| Install fails | Check `env/local/logs/install-chatbot-*.log`, then re-run (idempotent). |
