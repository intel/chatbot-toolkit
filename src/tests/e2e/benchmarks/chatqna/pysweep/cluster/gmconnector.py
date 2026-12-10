# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from kr8s.objects import APIObject

GMC_NAME = "chatqna"


class GMConnector(APIObject):
    """Minimal kr8s binding for GMC's ``GMConnector``."""

    kind = "GMConnector"
    version = "gmc.erag.intel.com/v1alpha3"
    endpoint = "gmconnectors"
    plural = "gmconnectors"
    singular = "gmconnector"
    namespaced = True


def find_step(spec: dict, step_name: str) -> tuple[str, int, dict]:
    """``(node, index, step)`` of the named step in a GMConnector spec."""
    # Lazy: properties/ imports this module, so a top-level import is circular.
    from ..properties.base import PropertyApplyError

    for node, body in (spec.get("nodes") or {}).items():
        for index, step in enumerate(body.get("steps") or []):
            if step.get("name") == step_name:
                return node, index, step
    raise PropertyApplyError(f"GMConnector has no '{step_name}' step.")


def step_config_value(spec: dict, step_name: str, key: str) -> str | None:
    """The step's ``internalService.config[key]``; GMC turns each such key into a container env var."""
    _, _, step = find_step(spec, step_name)
    return ((step.get("internalService") or {}).get("config") or {}).get(key)


def step_config_patch(spec: dict, step_name: str, key: str, value: str | None) -> list[dict] | None:
    """JSON patch setting (or, for None, removing) one step config key; None when already so."""
    node, index, step = find_step(spec, step_name)
    config = (step.get("internalService") or {}).get("config")
    base = f"/spec/nodes/{node}/steps/{index}/internalService"
    if value is None:
        if config is None or key not in config:
            return None
        return [{"op": "remove", "path": f"{base}/config/{key}"}]
    if config is not None and config.get(key) == value:
        return None
    if config is None:
        return [{"op": "add", "path": f"{base}/config", "value": {key: value}}]
    return [{"op": "add", "path": f"{base}/config/{key}", "value": value}]


def rollout_complete(deployment: dict) -> bool:
    meta, spec, status = deployment.get("metadata", {}), deployment.get("spec", {}), deployment.get("status", {})
    wanted = spec.get("replicas", 1)
    return (
        status.get("observedGeneration", 0) >= meta.get("generation", 0)
        and status.get("updatedReplicas", 0) == wanted
        and status.get("readyReplicas", 0) == wanted
        and status.get("availableReplicas", 0) == wanted
        and status.get("replicas", 0) == wanted
    )
