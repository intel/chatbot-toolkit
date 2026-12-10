# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..provenance.paths import is_file

logger = logging.getLogger(__name__)

EXECUTABLE_ENV_VAR = "PYSWEEP_MODEL_MANAGER"
# app_inference_models labels the models it deploys so a later install still owns them.
OWNER_LABEL = "erag.intel.com/managed-by=app_inference_models"
DEPLOY_WAIT_S = 3 * 3600
UNDEPLOY_WAIT_S = 600
DRY_RUN_TIMEOUT_S = 300
OUTPUT_TAIL_LINES = 20


class ModelManagerError(Exception):
    """Raised when the model-manager CLI is missing or a command fails."""


@dataclass(frozen=True)
class Sizing:
    """A model's serving size; None fields fall back to the catalog entry."""

    cpu: str | None = None
    memory: str | None = None
    replicas: int | None = None

    def argv(self) -> list[str]:
        argv = []
        for flag, value in (("--cpu", self.cpu), ("--memory", self.memory), ("--replicas", self.replicas)):
            if value is not None:
                argv += [flag, str(value)]
        return argv


def _tail(text: str) -> str:
    return "\n".join((text or "").strip().splitlines()[-OUTPUT_TAIL_LINES:])


class ModelManager:
    """The ai-solutions ``./model-manager`` CLI, run against one env's catalog as app_inference_models runs it."""

    def __init__(self, catalog: Path, cpu_policy: str | None = None, executable: Path | None = None, run=subprocess.run):
        self.catalog = Path(catalog)
        self.cpu_policy = cpu_policy
        # The catalog is <deploy root>/env/<env>/models-rag.yaml; the wrapper sits in the deploy root.
        configured = os.getenv(EXECUTABLE_ENV_VAR)
        self.executable = Path(executable or configured or self.catalog.parent.parent.parent / "model-manager")
        self._run = run

    def environment(self) -> dict[str, str]:
        env_name = self.catalog.parent.name
        # Without MM_CONFIG the wrapper picks the inference repo's catalog; TKM_ENV avoids its tty prompt.
        env = {**os.environ, "MM_CONFIG": str(self.catalog), "TKM_ENV": env_name, "ES_ENV": env_name}
        if self.cpu_policy:
            env["MM_CPU_POLICY"] = self.cpu_policy
        return env

    def deploy_argv(self, name: str, sizing: Sizing = Sizing(), dry_run: bool = False) -> list[str]:
        argv = [str(self.executable), "deploy", name, *sizing.argv(), "--label", OWNER_LABEL]
        if dry_run:
            return argv + ["--dry-run"]
        return argv + ["--wait", "--wait-timeout", str(DEPLOY_WAIT_S)]

    def undeploy_argv(self, name: str) -> list[str]:
        return [str(self.executable), "undeploy", name, "--wait", "--wait-timeout", str(UNDEPLOY_WAIT_S)]

    def _call(self, argv: list[str], timeout: float) -> str:
        if not is_file(self.executable):
            raise ModelManagerError(f"model-manager not found at {self.executable}; set {EXECUTABLE_ENV_VAR}.")
        logger.info("Running %s", " ".join(argv))
        try:
            result = self._run(argv, env=self.environment(), capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise ModelManagerError(f"{' '.join(argv)} did not finish in {timeout:.0f}s.") from exc
        except OSError as exc:
            raise ModelManagerError(f"Cannot run {argv[0]}: {exc}") from exc
        if result.returncode != 0:
            raise ModelManagerError(
                f"{' '.join(argv)} exited {result.returncode}:\n{_tail(result.stdout)}\n{_tail(result.stderr)}".rstrip()
            )
        return result.stdout

    def deploy(self, name: str, sizing: Sizing = Sizing()) -> None:
        """Deploy ``name`` and block until it is Ready; idempotent."""
        self._call(self.deploy_argv(name, sizing), timeout=DEPLOY_WAIT_S + 600)

    def dry_run(self, name: str, sizing: Sizing = Sizing()) -> None:
        """Render ``name``'s manifest without applying it; raises if model-manager cannot."""
        self._call(self.deploy_argv(name, sizing, dry_run=True), timeout=DRY_RUN_TIMEOUT_S)

    def undeploy(self, name: str) -> None:
        """Remove ``name``'s serving pods (weights stay on the PVC) and wait for them to go."""
        self._call(self.undeploy_argv(name), timeout=UNDEPLOY_WAIT_S + 300)
