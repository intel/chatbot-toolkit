# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace

import allure
import pytest

from tests.e2e.benchmarks.chatqna.pysweep import pysweep_bench as psb
from tests.e2e.benchmarks.chatqna.pysweep.cluster import served_model
from tests.e2e.benchmarks.chatqna.pysweep.cluster.model_manager import ModelManagerError, Sizing
from tests.e2e.benchmarks.chatqna.pysweep.cluster.served_model import ServedModel
from tests.e2e.benchmarks.chatqna.pysweep.config import load_config
from tests.e2e.benchmarks.chatqna.pysweep.properties.base import PropertyApplyError
from tests.e2e.validation.pysweep.test_config_unit import CLIENT
from tests.e2e.validation.pysweep.test_llm_model_unit import CATALOG
from tests.e2e.validation.pysweep.test_pysweep_bench_unit import SERVED_TOKENIZER


def _config(models):
    return load_config({"client": CLIENT, "llms": {"model": models}})


class Manager:
    failing: dict = {}
    dry_runs: list = []

    def __init__(self, catalog, cpu_policy=None):
        self.catalog = catalog
        self.cpu_policy = cpu_policy

    def dry_run(self, name, sizing=Sizing()):
        Manager.dry_runs.append((name, sizing))
        if name in self.failing:
            raise ModelManagerError(self.failing[name])


@pytest.fixture
def env(tmp_path, monkeypatch):
    catalog = tmp_path / "models-rag.yaml"
    catalog.write_text(CATALOG)
    monkeypatch.setenv("PYSWEEP_MODEL_CATALOG", str(catalog))
    build = {"kubernetes_cpu_policy": "nri-balloons", "kubernetes_accelerator": "cpu"}
    from tests.e2e.benchmarks.chatqna.pysweep.cluster import inference

    # The cluster as the preflight reads it, driven by the install settings it reflects.
    monkeypatch.setattr(inference, "accelerator", lambda: "cpu" if build["kubernetes_accelerator"] == "cpu" else "gpu")
    monkeypatch.setattr(inference, "cpu_policy",
                        lambda: None if build["kubernetes_cpu_policy"] == "best-effort" else "nri-balloons")
    monkeypatch.setattr(psb, "legacy_vllm_configmap_exists", lambda: False)
    monkeypatch.setattr(Manager, "failing", {})
    monkeypatch.setattr(Manager, "dry_runs", [])
    return SimpleNamespace(catalog=catalog, build=build, loaded=[],
                           sizer=lambda name: Sizing(cpu="24", memory="64Gi", replicas=4))


class Tokenizer:
    def __init__(self, rejects=False):
        self.rejects = rejects
        self.templates = []

    def apply_chat_template(self, messages, chat_template=None, tokenize=True):
        assert [m["role"] for m in messages] == ["system", "user"] and tokenize is False
        self.templates.append(chat_template)
        if self.rejects and chat_template is None:
            raise ValueError("Conversation roles must alternate user/assistant/user/assistant/...")
        return "rendered"


def _verify(config, env, tokenizer_error=None, tokenizer=None):
    def loader(model_id):
        env.loaded.append(model_id)
        if tokenizer_error:
            raise tokenizer_error
        return tokenizer or Tokenizer()

    psb.llm_model_verify(config, tokenizer_loader=loader, manager_cls=Manager, sizer=env.sizer)


@allure.feature("pysweep")
def test_verify_is_a_no_op_without_llms_model(env):
    _verify(load_config({"client": CLIENT}), env)
    assert env.loaded == []


@allure.feature("pysweep")
def test_verify_passes_deployable_llms_and_loads_their_tokenizers(env):
    _verify(_config(["llama3-8b-awq", "qwen3-14b"]), env)
    assert env.loaded == ["casperhansen/llama-3-8b-instruct-awq", "Qwen/Qwen3-14B"]


@allure.feature("pysweep")
def test_verify_reports_every_problem_at_once(env):
    Manager.failing = {"qwen3-14b": "exited 1"}
    with pytest.raises(psb.PreflightError) as err:
        _verify(_config(["missing", "nomic-embed", "qwen3-14b"]), env)
    message = str(err.value)
    assert "'missing' is not in" in message
    assert "embed model" in message
    assert "model-manager cannot render it: exited 1" in message


@allure.feature("pysweep")
def test_verify_reports_an_unloadable_tokenizer(env):
    with pytest.raises(psb.PreflightError, match="cannot load the tokenizer of Qwen/Qwen3-14B"):
        _verify(_config("qwen3-14b"), env, tokenizer_error=OSError("gated repo"))


@allure.feature("pysweep")
@pytest.mark.parametrize("key, value, fragment", [
    ("kubernetes_accelerator", "intel-gpu", "CPU only"),
    ("kubernetes_cpu_policy", "best-effort", "best-effort"),
])
def test_verify_rejects_deployments_it_cannot_reproduce(env, key, value, fragment):
    env.build[key] = value
    with pytest.raises(psb.PreflightError, match=fragment):
        _verify(_config("qwen3-14b"), env)


@allure.feature("pysweep")
def test_verify_rejects_a_legacy_vllm_configmap(env, monkeypatch):
    monkeypatch.setattr(psb, "legacy_vllm_configmap_exists", lambda: True)
    with pytest.raises(psb.PreflightError, match="vllm-config"):
        _verify(_config("qwen3-14b"), env)


class FakeProp:
    def __init__(self, declared=None, fail=None):
        self.log = []
        self._declared = declared
        self.fail = fail
        self.served = SimpleNamespace(
            serving=lambda model: {"replicas": 4, "cpu": "24", "memory": "24Gi", "image": "vllm:0.24.0"}
        )

    def read(self):
        return "llama3-8b-awq"

    def declared(self):
        return self._declared

    def serve(self, model, sizing):
        if self.fail:
            raise self.fail
        self.log.append(("serve", model, sizing))

    def declare(self, model):
        self.log.append(("declare", model))

    def wait_until_ready(self, model):
        self.log.append(("wait", model))


@allure.feature("pysweep")
def test_restore_redeploys_the_original_model_with_its_original_size(env):
    prop = FakeProp()
    with psb.llm_model_restored(_config("qwen3-14b"), prop_factory=lambda: prop) as outcome:
        prop.log.append(("sweep",))
    assert prop.log == [
        ("sweep",),
        ("serve", "llama3-8b-awq", Sizing(cpu="24", memory="24Gi", replicas=4)),
        ("declare", None),
        ("wait", "llama3-8b-awq"),
    ]
    assert outcome.ok


@allure.feature("pysweep")
def test_restore_puts_back_a_pre_existing_override(env):
    prop = FakeProp(declared="llama3-8b-awq")
    with psb.llm_model_restored(_config("qwen3-14b"), prop_factory=lambda: prop):
        pass
    assert ("declare", "llama3-8b-awq") in prop.log


@allure.feature("pysweep")
def test_restore_runs_when_the_sweep_fails(env):
    prop = FakeProp()
    with pytest.raises(RuntimeError):
        with psb.llm_model_restored(_config("qwen3-14b"), prop_factory=lambda: prop):
            raise RuntimeError("run failed")
    assert prop.log[0][:2] == ("serve", "llama3-8b-awq")


@allure.feature("pysweep")
def test_a_failed_restore_is_reported_not_raised(env):
    prop = FakeProp(fail=PropertyApplyError("deploy exited 1"))
    with psb.llm_model_restored(_config("qwen3-14b"), prop_factory=lambda: prop) as outcome:
        pass
    assert not outcome.ok


@allure.feature("pysweep")
def test_no_restore_without_llms_model(env):
    def factory():
        raise AssertionError("must not touch the model")

    with psb.llm_model_restored(load_config({"client": CLIENT}), prop_factory=factory) as outcome:
        pass
    assert outcome.ok


class Llmisvc:
    def __init__(self, name, raw=None):
        self.name = name
        self.raw = raw or {}


@allure.feature("pysweep")
def test_serving_reads_size_and_image(monkeypatch):
    raw = {"spec": {"replicas": 4, "template": {"containers": [
        {"image": "docker.io/vllm/vllm-openai-cpu:v0.24.0",
         "resources": {"requests": {"cpu": 24, "memory": "24Gi"}}}
    ]}}}
    monkeypatch.setattr(served_model, "LLMInferenceService", SimpleNamespace(
        get=lambda name, namespace=None: Llmisvc(name, raw),
        list=lambda namespace=None: [Llmisvc("qwen3-14b"), Llmisvc("nomic-embed")],
    ))
    assert ServedModel().serving("llama3-8b-awq") == {
        "replicas": 4, "cpu": "24", "memory": "24Gi", "image": "docker.io/vllm/vllm-openai-cpu:v0.24.0",
    }
    assert ServedModel().deployed() == ["nomic-embed", "qwen3-14b"]


@allure.feature("pysweep")
def test_serving_snapshot_only_for_swept_models(monkeypatch):
    monkeypatch.setattr(psb.ServedModel, "serving", lambda self, model: {"replicas": 1, "cpu": "32"})
    assert psb.serving_snapshot({"llms.max_new_tokens": 128}) == {}
    assert psb.serving_snapshot({"llms.model": "qwen3-14b"}) == {
        "llms.serving.replicas": 1, "llms.serving.cpu": "32",
    }


@allure.feature("pysweep")
@pytest.mark.parametrize("restored, exit_code", [(True, 0), (False, 1)])
def test_main_records_the_serving_size_and_fails_on_a_failed_restore(monkeypatch, tmp_path, restored, exit_code):
    import json
    from contextlib import contextmanager

    from tests.e2e.validation.pysweep import test_pysweep_bench_unit as bench_tests

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(psb, "collect_metadata", lambda: json.loads(json.dumps(bench_tests.METADATA)))
    monkeypatch.setattr(psb, "edp_enabled", lambda: False)
    monkeypatch.setattr(bench_tests.deployment, "deployment_config", lambda: bench_tests.DEPLOYMENT)
    monkeypatch.setattr(psb, "credentials_verify", lambda benchmark_args: None)
    monkeypatch.setattr(psb, "runtime_settings_restored", bench_tests._no_runtime_restore)
    cfg = load_config({"client": bench_tests.CLIENT, "llms": {"model": ["llama3-8b-awq", "qwen3-14b"]}})
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(psb, "llm_model_verify", lambda config: None)
    monkeypatch.setattr(psb, "apply_combination", lambda c, f: {s.path: s.value for s in c})
    monkeypatch.setattr(psb.ServedModel, "serving", lambda self, model: {"replicas": 1, "cpu": "32"})
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", bench_tests._passthrough_provision)
    bench_tests._install_fake_benchmark(monkeypatch, bench_tests.FakeBenchmark())

    @contextmanager
    def restored_cm(config):
        outcome = psb.RestoreOutcome()
        yield outcome
        outcome.ok = restored

    monkeypatch.setattr(psb, "llm_model_restored", restored_cm)

    assert psb.main(["--sweep", "ignored.yaml", "--summaries", str(tmp_path / "out")]) == exit_code
    runs = json.loads((tmp_path / "out" / "results.json").read_text())["runs"]
    assert [r["settings"]["observed"]["llms"]["model"] for r in runs] == ["llama3-8b-awq", "qwen3-14b"]
    assert runs[0]["settings"]["observed"]["llms"]["serving"] == {"replicas": 1, "cpu": "32"}


@allure.feature("pysweep")
def test_verify_rejects_a_chat_template_without_a_system_role(env):
    with pytest.raises(psb.PreflightError, match="chat template rejects the pipeline's system"):
        _verify(_config("qwen3-14b"), env, tokenizer=Tokenizer(rejects=True))


@allure.feature("pysweep")
def test_verify_renders_the_catalogs_chat_template_override(env):
    env.catalog.write_text(CATALOG.replace(
        "    model_id: Qwen/Qwen3-14B\n", "    model_id: Qwen/Qwen3-14B\n    chat_template: '{{ messages }}'\n"
    ))
    tokenizer = Tokenizer(rejects=True)
    _verify(_config("qwen3-14b"), env, tokenizer=tokenizer)
    assert tokenizer.templates == ["{{ messages }}"]


@allure.feature("pysweep")
def test_a_chat_template_file_is_not_rendered():
    assert psb.chat_template_problem(Tokenizer(rejects=True), "chat-templates/mistral.jinja") is None


@allure.feature("pysweep")
def test_verify_dry_runs_each_model_with_its_installer_sizing(env):
    _verify(_config(["llama3-8b-awq", "qwen3-14b"]), env)
    assert Manager.dry_runs == [(name, Sizing(cpu="24", memory="64Gi", replicas=4))
                                for name in ("llama3-8b-awq", "qwen3-14b")]


@allure.feature("pysweep")
def test_verify_reports_a_model_the_calculator_cannot_place(env):
    def sizer(name):
        raise PropertyApplyError(f"Cannot size {name}: The calculator returned 0 LLM replicas")

    env.sizer = sizer
    with pytest.raises(psb.PreflightError, match="returned 0 LLM replicas"):
        _verify(_config("qwen3-14b"), env)
    assert Manager.dry_runs == []
