# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace

import allure
import pytest

from tests.e2e.benchmarks.chatqna.pysweep.cluster import gmconnector, model_catalog
from tests.e2e.benchmarks.chatqna.pysweep.cluster.model_manager import ModelManagerError, Sizing
from tests.e2e.benchmarks.chatqna.pysweep.config import ConfigError, load_config
from tests.e2e.benchmarks.chatqna.pysweep.properties import llm_model as lm
from tests.e2e.benchmarks.chatqna.pysweep.properties.base import Plane, PropertyApplyError, PropertyReadError
from tests.e2e.validation.pysweep.test_config_unit import CLIENT

CATALOG = """\
defaults:
  runtime: vllm
models:
  - name: llama3-8b-awq
    model_id: casperhansen/llama-3-8b-instruct-awq
    category: llm
    server_version: "0.24.0"
    cpu: 32
    memory: 24Gi
  - name: qwen3-14b
    model_id: Qwen/Qwen3-14B
    category: llm
  - name: old-engine
    model_id: org/old
    category: llm
    server_version: "0.1.0"
  - name: no-id
    category: llm
  - name: nomic-embed
    model_id: nomic-ai/nomic-embed-text-v1
    category: embed
runtimes:
  vllm:
    default_version: "0.24.0"
    categories:
      llm:
        defaults: { cpu: 8, memory: "16Gi" }
    versions:
      "0.24.0":
        image: docker.io/vllm/vllm-openai-cpu:v0.24.0
"""


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "models-rag.yaml"
    path.write_text(CATALOG)
    return path


def _spec(llm_config=None):
    llm = {"name": "Llm", "internalService": {"serviceName": "llm-svc"}}
    if llm_config is not None:
        llm["internalService"]["config"] = llm_config
    return {"nodes": {"root": {"steps": [{"name": "Retriever"}, llm]}}}


class Cluster:
    """Fake model-manager, served model and GMConnector sharing one call log."""

    def __init__(self, deployed, pointed="llama3-8b-awq", llm_config=None):
        self.log = []
        self.deployed_models = list(deployed)
        self.pointed_model = pointed
        self.ready = True
        self.fail_deploy = None
        self.sizes = {}
        self.spec = _spec({"endpoint": "/v1/chat/completions"} if llm_config is None else llm_config)

    def undeploy(self, name):
        self.log.append(("undeploy", name))
        self.deployed_models.remove(name)

    def deploy(self, name, sizing=Sizing()):
        if self.fail_deploy:
            raise self.fail_deploy
        self.log.append(("deploy", name, sizing))
        if name not in self.deployed_models:
            self.deployed_models.append(name)

    def deployed(self):
        return sorted(self.deployed_models)

    def serving(self, name):
        return self.sizes.get(name, {"replicas": 1, "cpu": "32", "memory": "24Gi", "image": "vllm"})

    def pointed(self):
        return self.pointed_model

    def read(self):
        if not self.ready:
            raise PropertyReadError("not Ready")
        return self.pointed_model

    def patch(self, patch, type=None):
        assert type == "json"
        self.log.append(("patch", patch))


@pytest.fixture
def make(monkeypatch, catalog):
    def build(cluster, **kwargs):
        monkeypatch.setattr(lm.GMConnector, "get", staticmethod(
            lambda name, namespace=None: SimpleNamespace(raw={"spec": cluster.spec}, patch=cluster.patch)
        ))
        kwargs.setdefault("sizer", lambda model: Sizing())
        prop = lm.LlmModel(manager=cluster, catalog=catalog, **kwargs)
        prop.served = cluster
        return prop

    return build


@allure.feature("pysweep")
def test_is_k8s_spec_plane():
    assert lm.LlmModel.plane == Plane.K8S_SPEC


@allure.feature("pysweep")
def test_step_config_patch_sets_removes_and_skips():
    assert gmconnector.step_config_patch(_spec({"a": "1"}), "Llm", "K", "v") == [
        {"op": "add", "path": "/spec/nodes/root/steps/1/internalService/config/K", "value": "v"}
    ]
    assert gmconnector.step_config_patch(_spec(), "Llm", "K", "v") == [
        {"op": "add", "path": "/spec/nodes/root/steps/1/internalService/config", "value": {"K": "v"}}
    ]
    assert gmconnector.step_config_patch(_spec({"K": "v"}), "Llm", "K", "v") is None
    assert gmconnector.step_config_patch(_spec({"K": "v"}), "Llm", "K", None) == [
        {"op": "remove", "path": "/spec/nodes/root/steps/1/internalService/config/K"}
    ]
    assert gmconnector.step_config_patch(_spec({"a": "1"}), "Llm", "K", None) is None
    assert gmconnector.step_config_patch(_spec(), "Llm", "K", None) is None


@allure.feature("pysweep")
def test_step_config_value_reads_the_key_or_none():
    assert gmconnector.step_config_value(_spec({"K": "v"}), "Llm", "K") == "v"
    assert gmconnector.step_config_value(_spec(), "Llm", "K") is None
    with pytest.raises(PropertyApplyError, match="no 'Llm' step"):
        gmconnector.step_config_value({"nodes": {}}, "Llm", "K")


@allure.feature("pysweep")
def test_apply_frees_other_llms_then_deploys_then_repoints(make):
    cluster = Cluster(deployed=["llama3-8b-awq", "nomic-embed"])
    make(cluster).apply("qwen3-14b")
    assert cluster.log == [
        ("undeploy", "llama3-8b-awq"),
        ("deploy", "qwen3-14b", Sizing()),
        ("patch", [{"op": "add", "path": "/spec/nodes/root/steps/1/internalService/config/LLM_MODEL_NAME",
                    "value": "qwen3-14b"}]),
    ]


@allure.feature("pysweep")
def test_apply_leaves_non_llm_and_uncatalogued_models_alone(make):
    cluster = Cluster(deployed=["nomic-embed", "bge-reranker-v2-m3", "qwen3-14b"])
    cluster.sizes["qwen3-14b"] = {"replicas": 1, "cpu": "8", "memory": "16Gi"}
    make(cluster).apply("qwen3-14b")
    assert [entry[0] for entry in cluster.log] == ["deploy", "patch"]


@allure.feature("pysweep")
def test_apply_redeploys_the_current_model_with_the_default_sizing(make):
    cluster = Cluster(deployed=["llama3-8b-awq"], llm_config={"LLM_MODEL_NAME": "llama3-8b-awq"})
    make(cluster).apply("llama3-8b-awq")
    assert cluster.log == [("deploy", "llama3-8b-awq", Sizing())]


@allure.feature("pysweep")
def test_apply_undeploys_the_model_first_when_its_size_changes(make):
    cluster = Cluster(deployed=["llama3-8b-awq"])
    cluster.sizes["llama3-8b-awq"] = {"replicas": 4, "cpu": "24", "memory": "24Gi"}
    make(cluster).apply("llama3-8b-awq")
    assert [entry[:2] for entry in cluster.log[:2]] == [("undeploy", "llama3-8b-awq"), ("deploy", "llama3-8b-awq")]


@allure.feature("pysweep")
def test_serve_keeps_the_model_when_the_explicit_size_matches(make):
    cluster = Cluster(deployed=["llama3-8b-awq", "qwen3-14b"])
    cluster.sizes["llama3-8b-awq"] = {"replicas": 4, "cpu": "24", "memory": "24Gi"}
    sizing = Sizing(cpu="24", memory="24Gi", replicas=4)
    make(cluster).serve("llama3-8b-awq", sizing)
    assert cluster.log == [("undeploy", "qwen3-14b"), ("deploy", "llama3-8b-awq", sizing)]


@allure.feature("pysweep")
def test_catalog_sizing_falls_back_to_the_category_and_one_replica(catalog):
    assert model_catalog.catalog_sizing("llama3-8b-awq", catalog) == {"cpu": "32", "memory": "24Gi", "replicas": 1}
    assert model_catalog.catalog_sizing("qwen3-14b", catalog) == {"cpu": "8", "memory": "16Gi", "replicas": 1}


@allure.feature("pysweep")
def test_a_failed_deploy_does_not_repoint_the_pipeline(make):
    cluster = Cluster(deployed=["llama3-8b-awq"])
    cluster.fail_deploy = ModelManagerError("deploy exited 1")
    with pytest.raises(PropertyApplyError, match="deploy exited 1"):
        make(cluster).apply("qwen3-14b")
    assert not any(entry[0] == "patch" for entry in cluster.log)


@allure.feature("pysweep")
def test_serve_takes_an_explicit_sizing(make):
    cluster = Cluster(deployed=["qwen3-14b"])
    sizing = Sizing(cpu="24", memory="24Gi", replicas=4)
    make(cluster).serve("llama3-8b-awq", sizing)
    assert cluster.log == [("undeploy", "qwen3-14b"), ("deploy", "llama3-8b-awq", sizing)]


@allure.feature("pysweep")
def test_declare_none_removes_the_override(make):
    cluster = Cluster(deployed=[], llm_config={"LLM_MODEL_NAME": "qwen3-14b"})
    prop = make(cluster)
    assert prop.declared() == "qwen3-14b"
    prop.declare(None)
    assert cluster.log == [
        ("patch", [{"op": "remove", "path": "/spec/nodes/root/steps/1/internalService/config/LLM_MODEL_NAME"}])
    ]


@allure.feature("pysweep")
def test_wait_until_ready_returns_once_rolled_out_on_the_model(make, monkeypatch):
    cluster = Cluster(deployed=["qwen3-14b"], pointed="llama3-8b-awq")
    rolled = {"metadata": {"generation": 2}, "spec": {"replicas": 1},
              "status": {"observedGeneration": 2, "updatedReplicas": 1, "readyReplicas": 1,
                         "availableReplicas": 1, "replicas": 1}}
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        cluster.pointed_model = "qwen3-14b"

    prop = make(cluster, sleep=sleep)
    monkeypatch.setattr(prop, "_deployment", lambda: rolled)
    prop.wait_until_ready("qwen3-14b")
    assert sleeps == [lm.POLL_INTERVAL_S]


@allure.feature("pysweep")
def test_wait_until_ready_times_out_on_the_old_model(make, monkeypatch):
    cluster = Cluster(deployed=["qwen3-14b"])
    ticks = iter([0.0, 5.0, 11.0])
    prop = make(cluster, clock=lambda: next(ticks), sleep=lambda s: None)
    monkeypatch.setattr(prop, "_deployment", lambda: {"metadata": {"generation": 2}, "status": {}})
    with pytest.raises(PropertyApplyError, match="did not converge"):
        prop.wait_until_ready("qwen3-14b", timeout=10.0)


@allure.feature("pysweep")
@pytest.mark.parametrize("name, fragment", [
    ("qwen3-14b", None),
    ("missing", "allowed LLMs: ['llama3-8b-awq', 'no-id', 'old-engine', 'qwen3-14b']"),
    ("nomic-embed", "embed model"),
    ("no-id", "no model_id"),
    ("old-engine", "no image"),
])
def test_llm_problems(catalog, name, fragment):
    problems = model_catalog.llm_problems(name, catalog)
    if fragment is None:
        assert problems == []
    else:
        assert any(fragment in p for p in problems), problems


@allure.feature("pysweep")
def test_the_deploy_catalog_is_the_envs_models_rag(tmp_path, monkeypatch):
    monkeypatch.delenv(model_catalog.DEPLOY_CATALOG_ENV_VAR, raising=False)
    monkeypatch.setenv("MM_CONFIG", str(tmp_path / "inference-models.yaml"))
    env = tmp_path / "env" / "local"
    env.mkdir(parents=True)
    (env / "models.yaml").write_text(CATALOG)
    (env / "models-rag.yaml").write_text(CATALOG)
    monkeypatch.setattr(model_catalog, "deploy_roots", lambda: (tmp_path,))
    assert model_catalog.deploy_catalog_path() == env / "models-rag.yaml"


@allure.feature("pysweep")
def test_a_missing_deploy_catalog_is_an_error(tmp_path, monkeypatch):
    monkeypatch.delenv(model_catalog.DEPLOY_CATALOG_ENV_VAR, raising=False)
    monkeypatch.setattr(model_catalog, "deploy_roots", lambda: (tmp_path,))
    with pytest.raises(model_catalog.CatalogError, match="models-rag.yaml"):
        model_catalog.deploy_catalog_path()


@allure.feature("pysweep")
def test_config_puts_the_model_outermost():
    combos = load_config({
        "client": CLIENT,
        "llms": {"model": ["llama3-8b-awq", "qwen3-14b"], "max_new_tokens": [128, 256]},
        "retriever": {"k": [5, 10]},
    }).deployment_combinations()
    assert [s.path for s in combos[0]] == ["llms.model", "llms.max_new_tokens", "retriever.k"]
    assert [c[0].value for c in combos] == ["llama3-8b-awq"] * 4 + ["qwen3-14b"] * 4


@allure.feature("pysweep")
@pytest.mark.parametrize("value, fragment", [
    ("casperhansen/llama-3-8b-instruct-awq", "HuggingFace repo id"),
    ("Llama3", "pattern"),
    ("", "pattern"),
])
def test_config_takes_catalog_names_only(value, fragment):
    with pytest.raises(ConfigError, match=fragment):
        load_config({"client": CLIENT, "llms": {"model": value}})


@allure.feature("pysweep")
def test_apply_deploys_with_the_sizers_result(make):
    cluster = Cluster(deployed=["llama3-8b-awq"])
    sized = Sizing(cpu="24", memory="64Gi", replicas=4)
    make(cluster, sizer=lambda model: sized).apply("qwen3-14b")
    assert ("deploy", "qwen3-14b", sized) in cluster.log


@allure.feature("pysweep")
def test_a_failing_sizer_is_an_apply_error(make):
    from tests.e2e.benchmarks.chatqna.pysweep.cluster.replica_sizing import SizingError

    def sizer(model):
        raise SizingError("The calculator returned 0 LLM replicas")

    cluster = Cluster(deployed=["llama3-8b-awq"])
    with pytest.raises(PropertyApplyError, match="Cannot size qwen3-14b: The calculator returned 0"):
        make(cluster, sizer=sizer).apply("qwen3-14b")
    assert cluster.log == []
