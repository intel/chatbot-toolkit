# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import subprocess
from types import SimpleNamespace

import allure
import pytest

from tests.e2e.benchmarks.chatqna.pysweep.cluster import model_manager as mm


@pytest.fixture
def deploy_root(tmp_path, monkeypatch):
    monkeypatch.delenv(mm.EXECUTABLE_ENV_VAR, raising=False)
    (tmp_path / "env" / "local").mkdir(parents=True)
    catalog = tmp_path / "env" / "local" / "models-rag.yaml"
    catalog.write_text("models: []\n")
    executable = tmp_path / "model-manager"
    executable.write_text("#!/bin/sh\n")
    return SimpleNamespace(root=tmp_path, catalog=catalog, executable=executable)


class Runner:
    def __init__(self, returncode=0, stdout="", stderr="", error=None):
        self.calls = []
        self.result = SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
        self.error = error

    def __call__(self, argv, env=None, capture_output=None, text=None, timeout=None):
        self.calls.append(SimpleNamespace(argv=argv, env=env, timeout=timeout))
        if self.error:
            raise self.error
        return self.result


@allure.feature("pysweep")
def test_the_executable_is_the_deploy_roots_wrapper(deploy_root):
    assert mm.ModelManager(deploy_root.catalog).executable == deploy_root.executable


@allure.feature("pysweep")
def test_the_executable_can_be_overridden(deploy_root, monkeypatch, tmp_path):
    monkeypatch.setenv(mm.EXECUTABLE_ENV_VAR, str(tmp_path / "mm"))
    assert mm.ModelManager(deploy_root.catalog).executable == tmp_path / "mm"


@allure.feature("pysweep")
def test_deploy_without_sizing_leaves_it_to_the_catalog(deploy_root):
    argv = mm.ModelManager(deploy_root.catalog).deploy_argv("qwen3-14b")
    assert argv == [str(deploy_root.executable), "deploy", "qwen3-14b", "--label", mm.OWNER_LABEL,
                    "--wait", "--wait-timeout", str(mm.DEPLOY_WAIT_S)]


@allure.feature("pysweep")
def test_deploy_passes_an_explicit_sizing(deploy_root):
    argv = mm.ModelManager(deploy_root.catalog).deploy_argv(
        "llama3-8b-awq", mm.Sizing(cpu="24", memory="24Gi", replicas=4)
    )
    assert argv[3:9] == ["--cpu", "24", "--memory", "24Gi", "--replicas", "4"]


@allure.feature("pysweep")
def test_dry_run_neither_waits_nor_applies(deploy_root):
    argv = mm.ModelManager(deploy_root.catalog).deploy_argv("qwen3-14b", dry_run=True)
    assert argv[-1] == "--dry-run"
    assert "--wait" not in argv


@allure.feature("pysweep")
def test_undeploy_waits_for_the_pods_to_go(deploy_root):
    argv = mm.ModelManager(deploy_root.catalog).undeploy_argv("llama3-8b-awq")
    assert argv == [str(deploy_root.executable), "undeploy", "llama3-8b-awq", "--wait", "--wait-timeout",
                    str(mm.UNDEPLOY_WAIT_S)]


@allure.feature("pysweep")
def test_runs_against_the_envs_catalog_like_the_install_role(deploy_root):
    runner = Runner()
    mm.ModelManager(deploy_root.catalog, cpu_policy="nri-balloons", run=runner).deploy("qwen3-14b")
    env = runner.calls[0].env
    assert env["MM_CONFIG"] == str(deploy_root.catalog)
    assert env["TKM_ENV"] == env["ES_ENV"] == "local"
    assert env["MM_CPU_POLICY"] == "nri-balloons"


@allure.feature("pysweep")
def test_without_a_cpu_policy_model_manager_detects_it(deploy_root, monkeypatch):
    monkeypatch.delenv("MM_CPU_POLICY", raising=False)
    runner = Runner()
    mm.ModelManager(deploy_root.catalog, run=runner).dry_run("qwen3-14b")
    assert "MM_CPU_POLICY" not in runner.calls[0].env


@allure.feature("pysweep")
def test_a_failed_command_reports_its_output(deploy_root):
    runner = Runner(returncode=1, stdout="[ERROR] Model 'x' not found\n")
    with pytest.raises(mm.ModelManagerError, match="exited 1:\n.*not found"):
        mm.ModelManager(deploy_root.catalog, run=runner).dry_run("x")


@allure.feature("pysweep")
def test_a_timeout_is_a_model_manager_error(deploy_root):
    runner = Runner(error=subprocess.TimeoutExpired(cmd="model-manager", timeout=1))
    with pytest.raises(mm.ModelManagerError, match="did not finish"):
        mm.ModelManager(deploy_root.catalog, run=runner).undeploy("llama3-8b-awq")


@allure.feature("pysweep")
def test_a_missing_executable_fails_before_running(deploy_root):
    deploy_root.executable.unlink()
    runner = Runner()
    with pytest.raises(mm.ModelManagerError, match="not found"):
        mm.ModelManager(deploy_root.catalog, run=runner).deploy("qwen3-14b")
    assert runner.calls == []
