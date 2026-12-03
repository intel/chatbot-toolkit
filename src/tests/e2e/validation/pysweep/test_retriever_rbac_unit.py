# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import allure
import pytest

from tests.e2e.benchmarks.chatqna.pysweep.config import ConfigError, load_config
from tests.e2e.benchmarks.chatqna.pysweep.properties import retriever_rbac as rr
from tests.e2e.benchmarks.chatqna.pysweep.properties.base import Plane, PropertyApplyError, PropertyReadError
from tests.e2e.validation.pysweep.test_config_unit import CLIENT


def _spec(retriever_config=None):
    retriever = {"name": "Retriever", "internalService": {"serviceName": "retriever-svc"}}
    if retriever_config is not None:
        retriever["internalService"]["config"] = retriever_config
    return {"nodes": {"root": {"steps": [{"name": "Embedding"}, retriever]}}}


class _Result:
    def __init__(self, stdout):
        self.stdout = stdout


class _Pod:
    def __init__(self, name, flag, terminating=False):
        self.name = name
        self.flag = flag
        self.metadata = {"deletionTimestamp": "now"} if terminating else {}

    def exec(self, command, container=None):
        assert container == rr.CONTAINER
        return _Result(self.flag.encode())


class _GMC:
    def __init__(self, spec):
        self.raw = {"spec": spec}
        self.patches = []

    def patch(self, patch, type=None):
        assert type == "json"
        self.patches.append(patch)


class _Deployment:
    def __init__(self, raw):
        self.raw = raw


def _rolled(generation=2, observed=2, updated=1, ready=1):
    return {
        "metadata": {"generation": generation},
        "spec": {"replicas": 1},
        "status": {"observedGeneration": observed, "updatedReplicas": updated, "readyReplicas": ready,
                   "availableReplicas": ready, "replicas": 1},
    }


@pytest.fixture
def cluster(monkeypatch):
    state = {"pods": [_Pod("r-1", "true")], "gmc": _GMC(_spec({"endpoint": "/v1/retrieve"})), "deployments": []}
    monkeypatch.setattr(rr.kr8s, "get", lambda kind, namespace=None, label_selector=None: list(state["pods"]))
    monkeypatch.setattr(rr.GMConnector, "get", staticmethod(lambda name, namespace=None: state["gmc"]))

    def deployment(name, namespace=None):
        assert name == rr.DEPLOYMENT
        raw = state["deployments"].pop(0) if len(state["deployments"]) > 1 else state["deployments"][0]
        return _Deployment(raw)

    monkeypatch.setattr(rr.kr8s.objects.Deployment, "get", staticmethod(deployment))
    return state


@allure.feature("pysweep")
def test_is_k8s_spec_plane():
    assert rr.RetrieverRbac.plane == Plane.K8S_SPEC


@allure.feature("pysweep")
@pytest.mark.parametrize("raw, expected", [("true", True), ("1", True), ("YES", True), ("false", False), ("", False)])
def test_parse_flag_follows_the_retrievers_own_parsing(raw, expected):
    assert rr.parse_flag(raw) is expected


@allure.feature("pysweep")
def test_patch_adds_the_flag_to_the_retriever_step_config():
    assert rr.rbac_patch(_spec({"endpoint": "/v1/retrieve"}), False) == [
        {"op": "add", "path": "/spec/nodes/root/steps/1/internalService/config/VECTOR_DB_RBAC", "value": "false"}
    ]


@allure.feature("pysweep")
def test_patch_creates_the_config_when_the_step_has_none():
    assert rr.rbac_patch(_spec(), True) == [
        {"op": "add", "path": "/spec/nodes/root/steps/1/internalService/config", "value": {"VECTOR_DB_RBAC": "true"}}
    ]


@allure.feature("pysweep")
def test_patch_is_none_when_the_gmconnector_already_sets_the_value():
    assert rr.rbac_patch(_spec({"VECTOR_DB_RBAC": "false"}), False) is None


@allure.feature("pysweep")
def test_patch_fails_without_a_retriever_step():
    with pytest.raises(PropertyApplyError, match="Retriever"):
        rr.rbac_patch({"nodes": {"root": {"steps": [{"name": "Embedding"}]}}}, True)


@allure.feature("pysweep")
@pytest.mark.parametrize("deployment, done", [
    (_rolled(), True),
    (_rolled(generation=3, observed=2), False),
    (_rolled(updated=0), False),
    (_rolled(ready=0), False),
])
def test_rollout_complete_needs_the_new_generation_ready(deployment, done):
    assert rr.rollout_complete(deployment) is done


@allure.feature("pysweep")
def test_read_returns_the_flag_live_pods_run_with(cluster):
    cluster["pods"] = [_Pod("r-1", "false"), _Pod("r-old", "true", terminating=True)]
    assert rr.RetrieverRbac().read() is False


@allure.feature("pysweep")
def test_read_fails_when_pods_disagree(cluster):
    cluster["pods"] = [_Pod("r-1", "false"), _Pod("r-2", "true")]
    with pytest.raises(PropertyReadError, match="disagree"):
        rr.RetrieverRbac().read()


@allure.feature("pysweep")
def test_read_fails_without_live_pods(cluster):
    cluster["pods"] = [_Pod("r-old", "true", terminating=True)]
    with pytest.raises(PropertyReadError, match="No live retriever pods"):
        rr.RetrieverRbac().read()


@allure.feature("pysweep")
def test_apply_patches_the_gmconnector(cluster):
    rr.RetrieverRbac().apply(False)
    assert cluster["gmc"].patches == [rr.rbac_patch(_spec({"endpoint": "/v1/retrieve"}), False)]


@allure.feature("pysweep")
def test_apply_writes_nothing_when_the_gmconnector_already_has_it(cluster):
    cluster["gmc"] = _GMC(_spec({"VECTOR_DB_RBAC": "true"}))
    rr.RetrieverRbac().apply(True)
    assert cluster["gmc"].patches == []


@allure.feature("pysweep")
def test_wait_until_ready_returns_once_rolled_out_with_the_new_value(cluster):
    cluster["deployments"] = [_rolled(generation=3, observed=2), _rolled(generation=3, observed=3)]
    cluster["pods"] = [_Pod("r-2", "false")]
    sleeps = []
    rr.RetrieverRbac(sleep=sleeps.append).wait_until_ready(False)
    assert sleeps == [rr.POLL_INTERVAL_S]


@allure.feature("pysweep")
def test_wait_until_ready_times_out_while_pods_keep_the_old_value(cluster):
    cluster["deployments"] = [_rolled()]
    ticks = iter([0.0, 0.0, 5.0, 11.0])
    prop = rr.RetrieverRbac(clock=lambda: next(ticks), sleep=lambda s: None)
    with pytest.raises(PropertyApplyError, match="did not converge"):
        prop.wait_until_ready(False, timeout=10.0)


@allure.feature("pysweep")
def test_config_accepts_a_bool_or_a_list_of_bools():
    combos = load_config({"client": CLIENT, "retriever": {"rbac": [True, False], "k": [5, 10]}}).deployment_combinations()
    assert [tuple(s.path for s in c) for c in combos][0] == ("retriever.rbac", "retriever.k")
    assert [c[0].value for c in combos] == [True, True, False, False]


@allure.feature("pysweep")
@pytest.mark.parametrize("value", ["yes", 1, "false"])
def test_config_rejects_non_bool_values(value):
    with pytest.raises(ConfigError):
        load_config({"client": CLIENT, "retriever": {"rbac": value}})
