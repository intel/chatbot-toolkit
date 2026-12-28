#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""app_inference_models: how GPU and CPU models of the chatqna_intel_gpu pipeline reach model-manager."""

from pathlib import Path

import pytest
import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

try:
    from ansible.template import trust_as_template
except ImportError:  # ansible-core < 2.19 templates plain strings
    def trust_as_template(source):
        return source

_DEPLOYMENT = Path(__file__).resolve().parents[4] / "deployment"
_ROLE = _DEPLOYMENT / "roles" / "app_inference_models"


def _yaml(path):
    return yaml.safe_load(path.read_text())


TASKS = {t["name"].split("| ", 1)[1]: t for t in _yaml(_ROLE / "tasks" / "install.yaml")}
CATALOG = _yaml(_DEPLOYMENT / "models.yaml")
CONFIG = _yaml(_DEPLOYMENT / "pipelines" / "chatqna_intel_gpu" / "config.yaml")


def _render(expression, variables):
    return Templar(loader=DataLoader(), variables=variables).template(trust_as_template(expression))


def _facts(models, auto_size=True):
    """The role's facts up to the deploy, for catalog-verbatim sizing."""
    v = {**_yaml(_ROLE / "defaults" / "main.yaml"), "inference_models": models, "_mm_catalog": CATALOG,
         "inference_auto_size": auto_size, "inference_model_manager_path": "model-manager"}
    for name in ("Extract baseline sizes per role from catalog", "Apply the sizes set in inference_models",
                 "Find the GPU models (catalog gpus)", "Decide whether to auto-size",
                 "CPU roles present in this pipeline"):
        task = TASKS[name]
        for item in models if "loop" in task else [None]:
            for key, value in task["ansible.builtin.set_fact"].items():
                v[key] = _render(value, {**v, "item": item})
    overrides = TASKS["Build per-role deploy overrides (catalog verbatim)"]["ansible.builtin.set_fact"]["_deploy_overrides"]
    v["_deploy_overrides"] = {
        role: {k: _render(e, v) for k, e in overrides[role].items()} for role in (m["role"] for m in models)}
    return v


def _argv(name, models=None, **extra):
    models = models or CONFIG["inference_models"]
    item = next(m for m in models if m["name"] == name)
    return _render(TASKS["Deploy models"]["ansible.builtin.command"]["argv"], {**_facts(models), **extra, "item": item})


@pytest.mark.parametrize("name", ["qwen3-32b-xpu", "bge-reranker-v2-m3-xpu"])
@pytest.mark.parametrize("policy", ["nri-balloons", "best-effort"])
def test_gpu_models_are_sized_by_the_catalog(name, policy):
    argv = _argv(name, kubernetes_cpu_policy=policy)
    assert argv[:5] == ["model-manager", "deploy", name, "--replicas", "1"]
    assert not {"--cpu", "--memory", "--env"} & set(argv)


def test_the_cpu_model_takes_the_sizes_of_the_pipeline_config():
    argv = _argv("nomic-embed")
    assert argv[argv.index("--cpu") + 1] == "8" and argv[argv.index("--replicas") + 1] == "2"
    assert argv[argv.index("--memory") + 1] == "8Gi"


def test_only_cpu_roles_count_for_cpu_sizing():
    assert _facts(CONFIG["inference_models"])["_roles_present"] == ["embedding"]


@pytest.mark.parametrize("models, auto_size, expected", [
    (CONFIG["inference_models"], True, False), (CONFIG["inference_models"], False, False),
    ([{"name": "llama3-8b-awq", "role": "llm"}], True, True),
    ([{"name": "llama3-8b-awq", "role": "llm"}], False, False)])
def test_auto_sizing_is_skipped_with_a_gpu_model(models, auto_size, expected):
    assert _facts(models, auto_size)["_auto_size"] is expected


def test_the_calculator_follows_the_auto_size_decision():
    assert TASKS["Compute replicas and adjusted LLM size"]["when"] == "_auto_size | bool"
    assert TASKS["Build per-role deploy overrides (catalog verbatim)"]["when"] == "not (_auto_size | bool)"
    assert "inference_auto_size" not in CONFIG


def test_the_default_llm_and_reranker_fit_on_one_card():
    entries = {m["name"]: m for m in CATALOG["models"]}
    categories = CATALOG["runtimes"]["vllm-xpu"]["categories"]

    def share(name):
        args = categories[entries[name]["category"]]["args"] + entries[name].get("args", [])
        return float(args[args.index("--gpu-memory-utilization") + 1])
    roles = {m["role"]: m["name"] for m in CONFIG["inference_models"]}
    assert entries[roles["llm"]]["gpus"] == 1
    assert share(roles["llm"]) + share(roles["reranking"]) < 1
