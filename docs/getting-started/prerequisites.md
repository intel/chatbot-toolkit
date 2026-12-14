# Prerequisites

[← Docs Index](../README.md)

Everything you need before Toolkit Manager installs Intel® Chatbot Toolkit on the platform.

---

## Platform prerequisites

Toolkit Manager installs and operates Intel® Chatbot Toolkit on the platform. The install target is `chatbot`. The platform provides Kubernetes, storage, observability, model serving, and authentication before the chatbot can be deployed.

> [!NOTE]
> The platform prerequisites (OS, storage backends, node configuration, and SSH setup) are owned by Toolkit Manager. See:
> - [Platform Prerequisites](https://github.com/intel/toolkit-manager/blob/main/docs/getting-started/prerequisites.md) for base requirements (OS, hardware, tooling, credentials)
> - [Multi-Node & BYO Cluster](https://github.com/intel/toolkit-manager/blob/main/docs/deployment/multi-node.md) for multi-node and bring-your-own-Kubernetes setups

---

## Hardware requirements for RAG

These are **additional** requirements on top of the platform. Sizing below assumes the platform and Intel® Inference Toolkit are already running.

### CPU-only deployment

To deploy Intel® Chatbot Toolkit on CPUs only (for example, Intel® Xeon® processors):

| Configuration | CPU cores | RAM | Disk | Notes |
|---|---|---|---|---|
| Standard minimum | 60 logical cores | 128 GB | 200 GB | Multi-user production workload |

> [!NOTE]
> Logical cores = hardware threads (vCPUs), not physical cores.

---

## Software prerequisites

> [!IMPORTANT]
> Gated models fail to deploy with an authorization error, not a clear message about the token. If you plan to serve Llama, Mistral, or Gemma, export `HF_TOKEN` **before** running `install chatbot`.

- **Hugging Face model access:** Ensure you have the necessary access to download and use the models your deployment will serve. Gated models (Llama, Mistral, Gemma) require a [Hugging Face token](https://huggingface.co/settings/tokens) exported as `HF_TOKEN` before install.

- **Multi-node clusters require ReadWriteMany (RWX) storage:** If deploying across multiple nodes, a CSI driver supporting `ReadWriteMany` access mode is required. Toolkit Manager can provision NFS (`storage_backend: nfs`) or NetApp Trident (`storage_backend: netapp-trident`). Single-node deployments use `local-path` by default. See [Platform Storage Documentation](https://github.com/intel/toolkit-manager/blob/main/docs/configuration/configuration.md#storage) for configuration.

---

## Cluster provisioning and storage

Cluster provisioning, operating system requirements, Kubernetes versions, storage backends, and node topology are owned by **Toolkit Manager**.

For those topics, see:
- [Platform Prerequisites](https://github.com/intel/toolkit-manager/blob/main/docs/getting-started/prerequisites.md) - OS, tooling, hardware minimums for the platform
- [Platform Quickstart](https://github.com/intel/toolkit-manager/blob/main/docs/getting-started/quickstart.md) - installing the cluster
- [Multi-Node & BYO Cluster](https://github.com/intel/toolkit-manager/blob/main/docs/deployment/multi-node.md) - multi-node and bring-your-own-Kubernetes setups
- [Storage Configuration](https://github.com/intel/toolkit-manager/blob/main/docs/configuration/configuration.md#storage) - NFS, Ceph, NetApp Trident

---

## Next steps

Once prerequisites are met, proceed to [Quickstart](quickstart.md) to deploy Intel® Chatbot Toolkit.

---

*Intel, the Intel logo, and Xeon are trademarks of Intel Corporation or its subsidiaries.*
