# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging
import time

import kr8s
from kr8s.objects import APIObject

from tests.e2e.validation.constants import CHATQNA_NAMESPACE

from .base import Plane, Property, PropertyApplyError, PropertyReadError

logger = logging.getLogger(__name__)

GMC_NAME = "chatqna"
STEP_NAME = "Retriever"
ENV_VAR = "VECTOR_DB_RBAC"
DEPLOYMENT = "retriever-svc-deployment"
POD_LABEL_SELECTOR = {"app.kubernetes.io/name": "retriever-usvc"}
CONTAINER = "retriever-usvc"
# The retriever's own parsing, in erag_retriever_microservice.py.
TRUTHY = {"true", "1", "t", "y", "yes"}
POLL_INTERVAL_S = 5.0


class GMConnector(APIObject):
    """Minimal kr8s binding for GMC's ``GMConnector``."""

    kind = "GMConnector"
    version = "gmc.erag.intel.com/v1alpha3"
    endpoint = "gmconnectors"
    plural = "gmconnectors"
    singular = "gmconnector"
    namespaced = True


def parse_flag(raw: str) -> bool:
    return str(raw).strip().lower() in TRUTHY


def find_step(spec: dict, step_name: str = STEP_NAME) -> tuple[str, int, dict]:
    """``(node, index, step)`` of the named step in a GMConnector spec."""
    for node, body in (spec.get("nodes") or {}).items():
        for index, step in enumerate(body.get("steps") or []):
            if step.get("name") == step_name:
                return node, index, step
    raise PropertyApplyError(f"GMConnector has no '{step_name}' step.")


def rbac_patch(spec: dict, desired: bool) -> list[dict] | None:
    """JSON patch setting the retriever step's ``VECTOR_DB_RBAC``; None when already set."""
    node, index, step = find_step(spec)
    value = "true" if desired else "false"
    config = (step.get("internalService") or {}).get("config")
    if config is not None and config.get(ENV_VAR) == value:
        return None
    base = f"/spec/nodes/{node}/steps/{index}/internalService"
    if config is None:
        return [{"op": "add", "path": f"{base}/config", "value": {ENV_VAR: value}}]
    return [{"op": "add", "path": f"{base}/config/{ENV_VAR}", "value": value}]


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


class RetrieverRbac(Property):
    """Whether the retriever filters vector search by the caller's EDP buckets (``VECTOR_DB_RBAC``)."""

    # Via the GMConnector: GMC's periodic re-render reverts a direct ConfigMap/Deployment edit.
    plane = Plane.K8S_SPEC

    def __init__(self, namespace: str = CHATQNA_NAMESPACE, clock=time.monotonic, sleep=time.sleep):
        self.namespace = namespace
        self.clock = clock
        self.sleep = sleep

    def _live_pods(self) -> list:
        try:
            pods = list(kr8s.get("pods", namespace=self.namespace, label_selector=POD_LABEL_SELECTOR))
        except Exception as exc:  # noqa: BLE001
            raise PropertyReadError(f"Cannot list retriever pods in ns/{self.namespace}: {exc}") from exc
        live = [pod for pod in pods if not pod.metadata.get("deletionTimestamp")]
        if not live:
            raise PropertyReadError(f"No live retriever pods in ns/{self.namespace} matching {POD_LABEL_SELECTOR}.")
        return live

    def _pod_flag(self, pod) -> bool:
        # Exec, not the ConfigMap: envFrom is resolved only at container start.
        try:
            result = pod.exec(["sh", "-c", f'printf %s "${ENV_VAR}"'], container=CONTAINER)
        except Exception as exc:  # noqa: BLE001
            raise PropertyReadError(f"Cannot read ${ENV_VAR} from pod {pod.name}: {exc}") from exc
        stdout = result.stdout.decode() if isinstance(result.stdout, bytes) else result.stdout
        return parse_flag(stdout)

    def read(self) -> bool:
        """Return the ``VECTOR_DB_RBAC`` every live retriever pod runs with."""
        flags = {pod.name: self._pod_flag(pod) for pod in self._live_pods()}
        if len(set(flags.values())) > 1:
            raise PropertyReadError(f"Retriever pods disagree on ${ENV_VAR}: {flags}")
        return next(iter(flags.values()))

    def is_satisfied(self, desired: bool) -> bool:
        return self.read() == bool(desired)

    def _gmconnector(self) -> GMConnector:
        try:
            return GMConnector.get(GMC_NAME, namespace=self.namespace)
        except Exception as exc:  # noqa: BLE001
            raise PropertyApplyError(f"Cannot get GMConnector {self.namespace}/{GMC_NAME}: {exc}") from exc

    def apply(self, desired: bool) -> None:
        """Set ``VECTOR_DB_RBAC`` in the GMConnector's retriever step; GMC rolls the retriever."""
        desired = bool(desired)
        gmc = self._gmconnector()
        patch = rbac_patch(gmc.raw.get("spec", {}), desired)
        if patch is None:
            logger.debug("GMConnector already sets %s=%s.", ENV_VAR, desired)
            return
        if self.is_satisfied(desired):
            logger.info("Retriever already runs with %s=%s; recording it in the GMConnector.", ENV_VAR, desired)
        logger.info("Setting retriever %s=%s in GMConnector %s/%s.", ENV_VAR, desired, self.namespace, GMC_NAME)
        try:
            gmc.patch(patch, type="json")
        except Exception as exc:  # noqa: BLE001
            raise PropertyApplyError(f"Cannot patch GMConnector {self.namespace}/{GMC_NAME}: {exc}") from exc

    def _deployment(self) -> dict:
        try:
            return kr8s.objects.Deployment.get(DEPLOYMENT, namespace=self.namespace).raw
        except Exception as exc:  # noqa: BLE001
            raise PropertyApplyError(f"Cannot get Deployment {self.namespace}/{DEPLOYMENT}: {exc}") from exc

    def wait_until_ready(self, desired: bool, timeout: float = 600.0) -> None:
        """Block until GMC has rolled the retriever and every live pod runs with ``desired``."""
        deadline = self.clock() + timeout
        last = "no observation yet"
        while True:
            deployment = self._deployment()
            if rollout_complete(deployment):
                try:
                    if self.is_satisfied(desired):
                        return
                    last = f"pods still run with {ENV_VAR}={not desired}"
                except PropertyReadError as exc:
                    last = str(exc)
            else:
                last = f"rollout in progress: {deployment.get('status')}"
            if self.clock() >= deadline:
                raise PropertyApplyError(f"Retriever did not converge to {ENV_VAR}={desired} in {timeout:.0f}s: {last}")
            self.sleep(POLL_INTERVAL_S)
