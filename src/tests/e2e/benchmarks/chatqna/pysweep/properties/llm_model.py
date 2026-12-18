# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import functools
import logging
import time
from pathlib import Path

import kr8s

from tests.e2e.validation.constants import CHATQNA_NAMESPACE, LLM_INFERENCE_NAMESPACE

from ..cluster import model_catalog
from ..cluster.gmconnector import GMC_NAME, GMConnector, rollout_complete, step_config_patch, step_config_value
from ..cluster.model_manager import ModelManager, ModelManagerError, Sizing
from ..cluster.replica_sizing import SizingError, installer_sizing
from ..cluster.served_model import ServedModel
from ..cluster.inference import InferenceDiscoveryError
from ..cluster.topology import TopologyError, probe_topology
from .base import Plane, Property, PropertyApplyError, PropertyReadError

logger = logging.getLogger(__name__)

STEP_NAME = "Llm"
ENV_VAR = "LLM_MODEL_NAME"
DEPLOYMENT = "llm-svc-deployment"
POLL_INTERVAL_S = 10.0
# Covers the llm-usvc rollout only; model-manager's own --wait covers the weight download.
READY_TIMEOUT_S = 1800.0


def default_model_manager() -> ModelManager:
    from ..cluster import inference

    return ModelManager(model_catalog.deploy_catalog_path(), cpu_policy=inference.cpu_policy())


@functools.lru_cache(maxsize=1)
def node_topology() -> dict:
    """The cluster's topology, probed once per process: it does not change during a sweep."""
    return probe_topology()


def default_sizer(model: str) -> Sizing:
    """Size ``model`` as app_inference_models would: the replica calculator over the live topology."""
    from ..cluster import inference

    return installer_sizing(model, inference.sizing_inputs(model), model_catalog.deploy_catalog_path(), node_topology)


class LlmModel(Property):
    """The catalog model the pipeline generates with: served by model-manager, pointed at via the GMConnector."""

    plane = Plane.K8S_SPEC

    def __init__(
        self,
        namespace: str = CHATQNA_NAMESPACE,
        inference_namespace: str = LLM_INFERENCE_NAMESPACE,
        manager: ModelManager | None = None,
        catalog: Path | None = None,
        sizing: Sizing | None = None,
        sizer=default_sizer,
        clock=time.monotonic,
        sleep=time.sleep,
    ):
        self.namespace = namespace
        self.served = ServedModel(namespace, inference_namespace)
        self._manager = manager
        self._catalog = catalog
        self.sizing = sizing
        self.sizer = sizer
        self.clock = clock
        self.sleep = sleep

    @property
    def manager(self) -> ModelManager:
        if self._manager is None:
            self._manager = default_model_manager()
        return self._manager

    @property
    def catalog(self) -> Path:
        return self._catalog or self.manager.catalog

    def read(self) -> str:
        return self.served.read()

    def _gmconnector(self) -> GMConnector:
        try:
            return GMConnector.get(GMC_NAME, namespace=self.namespace)
        except Exception as exc:  # noqa: BLE001
            raise PropertyApplyError(f"Cannot get GMConnector {self.namespace}/{GMC_NAME}: {exc}") from exc

    def declared(self) -> str | None:
        """The model the GMConnector's Llm step names, or None when it leaves the installed one."""
        return step_config_value(self._gmconnector().raw.get("spec", {}), STEP_NAME, ENV_VAR)

    def declare(self, model: str | None) -> None:
        """Point the GMConnector's Llm step at ``model`` (None removes the override); GMC rolls llm-usvc."""
        gmc = self._gmconnector()
        patch = step_config_patch(gmc.raw.get("spec", {}), STEP_NAME, ENV_VAR, model)
        if patch is None:
            return
        if model is None:
            logger.info("Removing %s from the Llm step of GMConnector %s/%s.", ENV_VAR, self.namespace, GMC_NAME)
        else:
            logger.info("Setting the Llm step's %s=%s in GMConnector %s/%s.", ENV_VAR, model, self.namespace, GMC_NAME)
        try:
            gmc.patch(patch, type="json")
        except Exception as exc:  # noqa: BLE001
            raise PropertyApplyError(f"Cannot patch GMConnector {self.namespace}/{GMC_NAME}: {exc}") from exc

    def _resized(self, desired: str, sizing: Sizing) -> bool:
        """Whether the deployed ``desired`` differs in size from what deploy would give it."""
        target = model_catalog.catalog_sizing(desired, self.catalog)
        for field in ("cpu", "memory", "replicas"):
            if getattr(sizing, field) is not None:
                target[field] = getattr(sizing, field)
        current = self.served.serving(desired)
        return any(target[field] is None or str(target[field]) != str(current[field]) for field in target)

    def sizing_for(self, model: str) -> Sizing:
        """The fixed sizing if one was given, else what the installer's replica calculator gives ``model``."""
        if self.sizing is not None:
            return self.sizing
        try:
            return self.sizer(model)
        except (SizingError, TopologyError, InferenceDiscoveryError, model_catalog.CatalogError) as exc:
            raise PropertyApplyError(f"Cannot size {model}: {exc}") from exc

    def serve(self, desired: str, sizing: Sizing | None = None) -> None:
        """Free the CPUs other LLMs (and a differently sized ``desired``) hold, then deploy ``desired``."""
        sizing = self.sizing_for(desired) if sizing is None else sizing
        try:
            llms = model_catalog.llm_names(self.catalog)
            for name in self.served.deployed():
                if name not in llms:
                    continue
                if name != desired:
                    logger.info("Undeploying %s to make room for %s.", name, desired)
                elif self._resized(desired, sizing):
                    # model-manager's placement pre-flight counts the old replicas' cores as taken.
                    logger.info("Undeploying %s to redeploy it with a different size.", name)
                else:
                    continue
                self.manager.undeploy(name)
            logger.info("Deploying %s with %s.", desired, " ".join(sizing.argv()) or "the catalog's sizing")
            self.manager.deploy(desired, sizing)
        except (ModelManagerError, PropertyReadError, model_catalog.CatalogError) as exc:
            raise PropertyApplyError(str(exc)) from exc

    def apply(self, desired: str) -> None:
        """Serve ``desired``, then repoint the pipeline at it."""
        self.serve(desired)
        # Only once the model answers: new llm-usvc pods' init container probes it.
        self.declare(desired)

    def _deployment(self) -> dict:
        try:
            return kr8s.objects.Deployment.get(DEPLOYMENT, namespace=self.namespace).raw
        except Exception as exc:  # noqa: BLE001
            raise PropertyApplyError(f"Cannot get Deployment {self.namespace}/{DEPLOYMENT}: {exc}") from exc

    def wait_until_ready(self, desired: str, timeout: float = READY_TIMEOUT_S) -> None:
        """Block until llm-usvc has rolled and every live pod generates with ``desired``."""
        deadline = self.clock() + timeout
        last = "no observation yet"
        while True:
            deployment = self._deployment()
            if rollout_complete(deployment):
                try:
                    if self.is_satisfied(desired):
                        return
                    last = f"pods still point at {self.served.pointed()!r}"
                except PropertyReadError as exc:
                    last = str(exc)
            else:
                last = f"rollout in progress: {deployment.get('status')}"
            if self.clock() >= deadline:
                raise PropertyApplyError(f"llm-usvc did not converge to {ENV_VAR}={desired} in {timeout:.0f}s: {last}")
            self.sleep(POLL_INTERVAL_S)
