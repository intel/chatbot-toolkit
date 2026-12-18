# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import logging
import re
import subprocess
import sys
from pathlib import Path

import yaml

from ..provenance.paths import REPO_ROOT
from . import model_catalog
from .model_manager import Sizing

logger = logging.getLogger(__name__)

CALCULATOR = REPO_ROOT / "deployment/scripts/calculate_replicas.py"
ROLE_DEFAULTS = REPO_ROOT / "deployment/roles/app_inference_models/defaults/main.yaml"
ROLES = ("llm", "embedding", "reranking")
CALCULATOR_TIMEOUT_S = 60


class SizingError(Exception):
    """Raised when the installer's replica calculator cannot size a model."""


def role_defaults(path: Path = ROLE_DEFAULTS) -> dict:
    try:
        return yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise SizingError(f"Cannot read app_inference_models defaults {path}: {exc}") from exc


def _gib(memory) -> int:
    return int(re.sub(r"[^0-9]", "", str(memory)) or 0)


def baselines(llm: str, build: dict, catalog_path: Path, defaults: dict) -> dict[str, dict]:
    """``{role: {cpu, memory}}``: the swept LLM plus the pipeline's own embedding and reranking models."""
    catalog = model_catalog.load_catalog(catalog_path)
    names = {m["role"]: m["name"] for m in build.get("inference_models") or [] if m.get("role") in ROLES}
    names["llm"] = llm
    sizes = {}
    for role, name in names.items():
        entry = catalog.get(name)
        if entry is None:
            raise SizingError(f"{role} model {name!r} is not in {catalog_path}.")
        sizes[role] = {
            "cpu": int(entry.get("cpu", defaults.get(f"inference_default_{role}_cpu"))),
            "memory": entry.get("memory", defaults.get(f"inference_default_{role}_memory")),
            "replicas": entry.get("replicas"),
        }
    return sizes


def calculator_argv(sizes: dict, build: dict, defaults: dict, topology: dict) -> list[str]:
    """The arguments app_inference_models passes to calculate_replicas.py."""

    def flag(key, default=False):
        return str(bool(build.get(key, defaults.get(key, default)))).lower()

    def size(role, field):
        if role not in sizes:
            return "0"
        return str(sizes[role][field] if field == "cpu" else _gib(sizes[role][field]))

    return [
        sys.executable, str(CALCULATOR),
        "--nodes-dict", json.dumps(topology),
        "--vllm-size", size("llm", "cpu"),
        "--embedding-size", size("embedding", "cpu"),
        "--reranking-size", size("reranking", "cpu"),
        "--throughput-mode", flag("inference_throughput_mode", True),
        "--edp-enabled", flag("edp_enabled"),
        "--telemetry-enabled", flag("telemetry_enabled"),
        "--vector-databases-enabled", flag("vector_databases_enabled"),
        "--max-replicas-per-node", str(int(build.get("inference_max_replicas_per_node",
                                                     defaults.get("inference_max_replicas_per_node", 10)))),
        "--vllm-memory-gib", size("llm", "memory"),
        "--embedding-memory-gib", size("embedding", "memory"),
        "--reranking-memory-gib", size("reranking", "memory"),
        "--num-routers", str(build.get("num_routers", len(build.get("inference_models") or []))),
    ]


def llm_sizing(output: dict, memory) -> Sizing:
    """The LLM's deploy size from the calculator's output, aggregated over AMX nodes like the role does."""
    nodes = [v for k, v in output.items() if k != "total_replicas" and v.get("amx_supported")]
    if not nodes:
        raise SizingError(f"The calculator found no AMX node to place the LLM on: {output}")
    replicas = sum(int(node["vllm"]["replicas"]) for node in nodes)
    if replicas <= 0:
        raise SizingError(f"The calculator returned 0 LLM replicas: {output}")
    return Sizing(cpu=str(nodes[0]["vllm"]["adjusted_cpu_size"]), memory=memory, replicas=replicas)


def installer_sizing(llm: str, build: dict, catalog_path: Path, topology_source, run=subprocess.run,
                     defaults: dict | None = None) -> Sizing:
    """What app_inference_models would deploy ``llm`` with if it were the pipeline's installed LLM."""
    defaults = role_defaults() if defaults is None else defaults
    sizes = baselines(llm, build, catalog_path, defaults)
    if not build.get("inference_auto_size", defaults.get("inference_auto_size", True)):
        llm_size = sizes["llm"]
        return Sizing(cpu=str(llm_size["cpu"]), memory=llm_size["memory"], replicas=int(llm_size["replicas"] or 1))
    argv = calculator_argv(sizes, build, defaults, topology_source())
    try:
        result = run(argv, capture_output=True, text=True, timeout=CALCULATOR_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SizingError(f"Cannot run {CALCULATOR}: {exc}") from exc
    if result.returncode != 0:
        raise SizingError(f"{CALCULATOR} exited {result.returncode}: {result.stderr.strip()[-500:]}")
    try:
        output = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise SizingError(f"{CALCULATOR} printed no JSON: {result.stdout[-500:]}") from exc
    sizing = llm_sizing(output, sizes["llm"]["memory"])
    logger.info("Installer sizing for %s: %s", llm, " ".join(sizing.argv()))
    return sizing
