# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging

import kr8s

from tests.e2e.validation.constants import CHATQNA_NAMESPACE, LLM_INFERENCE_NAMESPACE

from .deployment import deployment_config

logger = logging.getLogger(__name__)

NRI_BALLOONS = ("kube-system", "nri-resource-policy-balloons")
GPU_RESOURCE_PREFIXES = ("gpu.intel.com/", "nvidia.com/gpu", "amd.com/gpu")
# The pipeline's own embedding and reranking models, as its microservices are configured.
PIPELINE_MODELS = {
    "embedding": ("embedding-usvc-config", "EMBEDDING_MODEL_NAME"),
    "reranking": ("reranking-usvc-config", "RERANKING_MODEL_NAME"),
}
VECTOR_DB_NAMESPACE = "vdb"
OWNER_LABEL = {"erag.intel.com/managed-by": "app_inference_models"}


class InferenceDiscoveryError(Exception):
    """Raised when the inference side of the deployment cannot be read from the cluster."""


def cpu_policy() -> str | None:
    """``nri-balloons`` when its DaemonSet runs, else None (kubelet-static or best-effort)."""
    namespace, name = NRI_BALLOONS
    try:
        kr8s.objects.DaemonSet.get(name, namespace=namespace)
    except kr8s.NotFoundError:
        return None
    return "nri-balloons"


def accelerator() -> str:
    """``gpu`` when any node offers a GPU resource, else ``cpu``."""
    for node in kr8s.get("nodes"):
        allocatable = (node.raw.get("status") or {}).get("allocatable") or {}
        if any(key.startswith(GPU_RESOURCE_PREFIXES) for key in allocatable):
            return "gpu"
    return "cpu"


def pipeline_models() -> dict[str, str]:
    """``{role: catalog name}`` of the embedding and reranking models the pipeline calls."""
    models = {}
    for role, (configmap, key) in PIPELINE_MODELS.items():
        try:
            data = kr8s.objects.ConfigMap.get(configmap, namespace=CHATQNA_NAMESPACE).raw.get("data") or {}
        except kr8s.NotFoundError:
            continue
        except Exception as exc:  # noqa: BLE001
            raise InferenceDiscoveryError(f"Cannot read ConfigMap {CHATQNA_NAMESPACE}/{configmap}: {exc}") from exc
        if data.get(key):
            models[role] = data[key]
    return models


def owned_models() -> list[str]:
    """Names of the LLMInferenceServices app_inference_models deployed (one router each)."""
    # Lazy: served_model pulls in properties/, which imports this module.
    from .served_model import LLMInferenceService

    return sorted(
        svc.name for svc in LLMInferenceService.list(namespace=LLM_INFERENCE_NAMESPACE, label_selector=OWNER_LABEL)
    )


def sizing_inputs(llm: str) -> dict:
    """The installer inputs calculate_replicas.py takes, read from the cluster; the rest default as in the role."""
    try:
        models = pipeline_models()
        routers = len(owned_models())
        vector_db = bool(list(kr8s.get("pods", namespace=VECTOR_DB_NAMESPACE)))
    except InferenceDiscoveryError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise InferenceDiscoveryError(f"Cannot read the inference deployment: {exc}") from exc
    inference_models = [{"name": llm, "role": "llm"}] + [{"name": name, "role": role} for role, name in models.items()]
    inputs = {
        "inference_models": inference_models,
        "num_routers": max(routers, len(inference_models)),
        "edp_enabled": deployment_config().edp_enabled,
        "vector_databases_enabled": vector_db,
    }
    logger.debug("Replica calculator inputs from the cluster: %s", inputs)
    return inputs
