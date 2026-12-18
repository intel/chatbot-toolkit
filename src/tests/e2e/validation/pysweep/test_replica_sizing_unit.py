# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from types import SimpleNamespace

import allure
import pytest

from tests.e2e.benchmarks.chatqna.pysweep.cluster import replica_sizing as rs
from tests.e2e.benchmarks.chatqna.pysweep.cluster import topology
from tests.e2e.benchmarks.chatqna.pysweep.cluster.model_manager import Sizing

CATALOG = """\
defaults:
  runtime: vllm
models:
  - name: llama3-8b-awq
    model_id: casperhansen/llama-3-8b-instruct-awq
    category: llm
    cpu: 32
    memory: 24Gi
  - name: qwen3-14b
    model_id: Qwen/Qwen3-14B
    category: llm
    cpu: 32
    memory: 64Gi
  - name: nomic-embed
    model_id: nomic-ai/nomic-embed-text-v1
    category: embed
    cpu: 4
    memory: 8Gi
  - name: bge-reranker-v2-m3
    model_id: BAAI/bge-reranker-v2-m3
    category: rerank
    cpu: 4
    memory: 6Gi
runtimes:
  vllm:
    default_version: "0.24.0"
    versions: {"0.24.0": {image: vllm}}
"""

BUILD = {
    "edp_enabled": True,
    "vector_databases_enabled": True,
    "inference_models": [
        {"name": "llama3-8b-awq", "role": "llm"},
        {"name": "nomic-embed", "role": "embedding"},
        {"name": "bge-reranker-v2-m3", "role": "reranking"},
    ],
}

# benchmark-gnr as the install's probe saw it: 2 NUMA nodes x 64 physical cores, 503 GiB.
GNR = {"localhost": {
    "numa_nodes": 2, "cpus_per_numa_node": 128, "total_memory_GiB": 503, "amx_supported": True,
    "physical_cpus_per_numa": {"0": ",".join(map(str, range(64))), "1": ",".join(map(str, range(64, 128)))},
}}


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "models-rag.yaml"
    path.write_text(CATALOG)
    return path


@allure.feature("pysweep")
@pytest.mark.parametrize("model, memory", [("llama3-8b-awq", "24Gi"), ("qwen3-14b", "64Gi")])
def test_the_real_calculator_gives_four_replicas_of_24_cpus_on_gnr(catalog, model, memory):
    # The install log of benchmark-gnr shows the same 4 x 24 for llama3-8b-awq.
    sizing = rs.installer_sizing(model, BUILD, catalog, lambda: GNR)
    assert sizing == Sizing(cpu="24", memory=memory, replicas=4)


@allure.feature("pysweep")
def test_argv_mirrors_app_inference_models(catalog):
    sizes = rs.baselines("qwen3-14b", BUILD, catalog, rs.role_defaults())
    argv = rs.calculator_argv(sizes, BUILD, rs.role_defaults(), GNR)
    args = dict(zip(argv[2::2], argv[3::2]))
    assert args["--vllm-size"] == "32" and args["--vllm-memory-gib"] == "64"
    assert args["--embedding-size"] == "4" and args["--embedding-memory-gib"] == "8"
    assert args["--reranking-size"] == "4" and args["--reranking-memory-gib"] == "6"
    assert args["--edp-enabled"] == "true" and args["--telemetry-enabled"] == "false"
    assert args["--throughput-mode"] == "true" and args["--max-replicas-per-node"] == "10"
    assert args["--num-routers"] == "3"
    assert json.loads(args["--nodes-dict"]) == GNR


@allure.feature("pysweep")
def test_a_pipeline_without_a_reranker_sizes_it_as_zero(catalog):
    build = {**BUILD, "inference_models": BUILD["inference_models"][:2]}
    sizes = rs.baselines("qwen3-14b", build, catalog, rs.role_defaults())
    args = dict(zip(*[iter(rs.calculator_argv(sizes, build, rs.role_defaults(), GNR)[2:])] * 2))
    assert args["--reranking-size"] == "0" and args["--num-routers"] == "2"


@allure.feature("pysweep")
def test_replicas_add_up_over_amx_nodes_only():
    output = {
        "a": {"amx_supported": True, "vllm": {"replicas": 2, "adjusted_cpu_size": 24}},
        "b": {"amx_supported": True, "vllm": {"replicas": 3, "adjusted_cpu_size": 24}},
        "srf": {"amx_supported": False, "vllm": {"replicas": 5, "adjusted_cpu_size": 16}},
        "total_replicas": 10,
    }
    assert rs.llm_sizing(output, "64Gi") == Sizing(cpu="24", memory="64Gi", replicas=5)


@allure.feature("pysweep")
def test_zero_replicas_is_an_error():
    with pytest.raises(rs.SizingError, match="0 LLM replicas"):
        rs.llm_sizing({"a": {"amx_supported": True, "vllm": {"replicas": 0, "adjusted_cpu_size": 0}}}, "64Gi")


@allure.feature("pysweep")
def test_without_auto_size_the_catalog_is_used_verbatim(catalog):
    probed = []
    sizing = rs.installer_sizing("qwen3-14b", {**BUILD, "inference_auto_size": False}, catalog,
                                 lambda: probed.append(1) or GNR)
    assert sizing == Sizing(cpu="32", memory="64Gi", replicas=1)
    assert probed == []


@allure.feature("pysweep")
def test_a_failing_calculator_is_a_sizing_error(catalog):
    def run(argv, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="Traceback ... ValueError")

    with pytest.raises(rs.SizingError, match="exited 1"):
        rs.installer_sizing("qwen3-14b", BUILD, catalog, lambda: GNR, run=run)


class _Pod:
    def __init__(self, node, ready=True):
        self.raw = {"spec": {"nodeName": node},
                    "status": {"phase": "Running", "containerStatuses": [{"ready": ready}]}}
        self.commands = []

    def exec(self, command, container=None):
        assert container == topology.CONTAINER
        self.commands.append(command)
        return SimpleNamespace(stdout=json.dumps(GNR["localhost"]).encode())


class _Api:
    def __init__(self, pods, exists=False):
        self.log, self.pods, self._exists = [], pods, exists
        api = self

        class DaemonSet:
            def __init__(self, manifest):
                self.raw = {"status": {}}
                api.log.append(("manifest", manifest["metadata"]["namespace"], manifest["metadata"]["name"]))

            def exists(self):
                return api._exists

            def create(self):
                api.log.append("create")

            def delete(self):
                api.log.append("delete")

            def refresh(self):
                self.raw = {"status": {"desiredNumberScheduled": len(api.pods)}}

        self.objects = SimpleNamespace(DaemonSet=DaemonSet)

    def get(self, kind, namespace=None, label_selector=None):
        assert (kind, namespace) == ("pods", topology.NAMESPACE)
        return list(self.pods)


@allure.feature("pysweep")
def test_the_probe_runs_the_roles_script_on_every_node_and_cleans_up():
    pods = [_Pod("node-a"), _Pod("node-b")]
    api = _Api(pods, exists=True)
    result = topology.probe_topology(sleep=lambda s: None, api=api)
    assert set(result) == {"node-a", "node-b"} and result["node-a"]["numa_nodes"] == 2
    assert pods[0].commands == [["sh", "-c", topology.PROBE_SCRIPT.read_text()]]
    assert api.log == [("manifest", "kube-system", "pysweep-topology-probe"), "delete", "create", "delete"]


@allure.feature("pysweep")
def test_the_probe_gives_up_and_still_cleans_up():
    api = _Api([_Pod("node-a", ready=False)])
    ticks = iter([0.0, 0.0, 400.0])
    with pytest.raises(topology.TopologyError, match="not Ready"):
        topology.probe_topology(clock=lambda: next(ticks), sleep=lambda s: None, api=api)
    assert api.log[-1] == "delete"
