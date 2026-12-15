# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace

import allure
import kr8s
import pytest

from tests.e2e.benchmarks.chatqna.pysweep.cluster import inference
from tests.e2e.validation.pysweep.test_pysweep_bench_unit import DEPLOYMENT


@pytest.fixture
def cluster(monkeypatch):
    state = SimpleNamespace(
        balloons=True,
        allocatable=[{"cpu": "256", "memory": "503Gi"}],
        configmaps={"embedding-usvc-config": {"EMBEDDING_MODEL_NAME": "nomic-embed"},
                    "reranking-usvc-config": {"RERANKING_MODEL_NAME": "bge-reranker-v2-m3"}},
        owned=["bge-reranker-v2-m3", "llama3-8b-awq", "nomic-embed"],
        vdb_pods=["milvus-0"],
    )

    def daemonset(name, namespace=None):
        if not state.balloons:
            raise kr8s.NotFoundError(name)
        return SimpleNamespace()

    def configmap(name, namespace=None):
        if name not in state.configmaps:
            raise kr8s.NotFoundError(name)
        return SimpleNamespace(raw={"data": state.configmaps[name]})

    def get(kind, namespace=None):
        if kind == "nodes":
            return [SimpleNamespace(raw={"status": {"allocatable": a}}) for a in state.allocatable]
        assert (kind, namespace) == ("pods", inference.VECTOR_DB_NAMESPACE)
        return list(state.vdb_pods)

    monkeypatch.setattr(inference.kr8s.objects.DaemonSet, "get", staticmethod(daemonset))
    monkeypatch.setattr(inference.kr8s.objects.ConfigMap, "get", staticmethod(configmap))
    monkeypatch.setattr(inference.kr8s, "get", get)
    from tests.e2e.benchmarks.chatqna.pysweep.cluster.served_model import LLMInferenceService

    monkeypatch.setattr(LLMInferenceService, "list",
                        staticmethod(lambda namespace=None, label_selector=None: [SimpleNamespace(name=n) for n in state.owned]))
    monkeypatch.setattr(inference, "deployment_config", lambda: DEPLOYMENT)
    return state


@allure.feature("pysweep")
def test_the_cpu_policy_is_nri_balloons_when_its_daemonset_runs(cluster):
    assert inference.cpu_policy() == "nri-balloons"
    cluster.balloons = False
    assert inference.cpu_policy() is None


@allure.feature("pysweep")
def test_gpu_nodes_are_detected(cluster):
    assert inference.accelerator() == "cpu"
    cluster.allocatable.append({"cpu": "64", "gpu.intel.com/xe": "8"})
    assert inference.accelerator() == "gpu"


@allure.feature("pysweep")
def test_sizing_inputs_are_the_pipelines_models_and_features(cluster):
    inputs = inference.sizing_inputs("qwen3-14b")
    assert inputs["inference_models"] == [
        {"name": "qwen3-14b", "role": "llm"},
        {"name": "nomic-embed", "role": "embedding"},
        {"name": "bge-reranker-v2-m3", "role": "reranking"},
    ]
    assert inputs["num_routers"] == 3
    assert inputs["vector_databases_enabled"] is True
    assert inputs["edp_enabled"] is DEPLOYMENT.edp_enabled


@allure.feature("pysweep")
def test_a_pipeline_without_a_reranker_or_vector_db(cluster):
    del cluster.configmaps["reranking-usvc-config"]
    cluster.vdb_pods = []
    cluster.owned = ["llama3-8b-awq", "nomic-embed"]
    inputs = inference.sizing_inputs("qwen3-14b")
    assert [m["role"] for m in inputs["inference_models"]] == ["llm", "embedding"]
    assert (inputs["num_routers"], inputs["vector_databases_enabled"]) == (2, False)
