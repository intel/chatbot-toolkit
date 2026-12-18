# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0


import allure
import pytest

from tests.e2e.benchmarks.chatqna.pysweep import pysweep_bench as psb
from tests.e2e.benchmarks.chatqna.pysweep.config import PropertySetting, load_config, load_run_config
from tests.e2e.benchmarks.chatqna.pysweep.properties.llm_model import LlmModel
from tests.e2e.benchmarks.chatqna.pysweep.properties.max_tokens import MaxNewTokens
from tests.e2e.validation.pysweep import test_pysweep_bench_unit as bench_tests

REAL_WARM_UP = psb.warm_up
REAL_WORKERS = psb.provisioned_workers


def _combination(model, tokens=128):
    return (PropertySetting("llms.model", LlmModel, model), PropertySetting("llms.max_new_tokens", MaxNewTokens, tokens))


@allure.feature("pysweep")
def test_warmup_runs_first_and_on_every_model_change():
    a1, a2, b = _combination("llama3-8b-awq"), _combination("llama3-8b-awq", 1024), _combination("qwen3-14b")
    assert psb.needs_warmup(1, a1, None)
    assert not psb.needs_warmup(2, a2, a1)
    assert psb.needs_warmup(3, b, a2)


@allure.feature("pysweep")
def test_a_sweep_without_llms_model_warms_up_once():
    first = (PropertySetting("llms.max_new_tokens", MaxNewTokens, 128),)
    second = (PropertySetting("llms.max_new_tokens", MaxNewTokens, 1024),)
    assert psb.needs_warmup(1, first, None) and not psb.needs_warmup(2, second, first)


@allure.feature("pysweep")
def test_the_warmup_overrides_users_and_duration_and_is_not_kept(tmp_path):
    fake = bench_tests.FakeBenchmark()
    client = load_config(bench_tests._client(concurrency=[8, 64])).client_combinations()[0]
    REAL_WARM_UP(fake, ["-s", "http://x/api", "-b", "uat.txt"], client, load_run_config({}), "served/model", "D1")
    (args, output_file), = fake.calls
    assert (args.c, args.d, args.m) == (128, "5m", "served/model")
    assert not output_file.exists()


@allure.feature("pysweep")
def test_a_zero_duration_turns_the_warmup_off():
    fake = bench_tests.FakeBenchmark()
    client = load_config(bench_tests._client()).client_combinations()[0]
    REAL_WARM_UP(fake, [], client, load_run_config({"warmup_duration": "0s"}), "served/model", "D1")
    assert fake.calls == []


@allure.feature("pysweep")
def test_enough_tokens_are_minted_for_the_warmup():
    config = load_config(bench_tests._client(concurrency=[1, 64]))
    assert REAL_WORKERS(config, load_run_config({})) == 128
    assert REAL_WORKERS(config, load_run_config({"warmup_concurrency": 32})) == 64
    assert REAL_WORKERS(config, load_run_config({"warmup_duration": "0s"})) == 64


@allure.feature("pysweep")
def test_main_warms_up_before_the_first_run_only_without_a_model_swap(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = load_config({"client": {**bench_tests.CLIENT, "concurrency": [1, 16]}, "llms": {"max_new_tokens": [128, 256]}})
    fake = bench_tests.FakeBenchmark()
    run_config = load_run_config({"warmup_duration": "1m"})
    monkeypatch.setattr(psb, "warm_up", REAL_WARM_UP)
    monkeypatch.setattr(psb, "provisioned_workers", REAL_WORKERS)
    monkeypatch.setattr(bench_tests.deployment, "deployment_config", lambda: bench_tests.DEPLOYMENT)
    monkeypatch.setattr(psb, "credentials_verify", lambda benchmark_args: None)
    monkeypatch.setattr(psb, "runtime_settings_restored", bench_tests._no_runtime_restore)
    monkeypatch.setattr(psb, "collect_metadata", lambda: dict(bench_tests.METADATA))
    monkeypatch.setattr(psb, "edp_enabled", lambda: False)
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(psb, "apply_combination", lambda c, f: {s.path: s.value for s in c})
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: bench_tests.SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", bench_tests._passthrough_provision)
    bench_tests._install_fake_benchmark(monkeypatch, fake)

    assert psb.main(["--sweep", "ignored.yaml", "--config", "ignored.yaml"]) == 0
    assert [(args.c, args.d) for args, _ in fake.calls] == [(128, "1m"), (1, "3m"), (16, "3m"), (1, "3m"), (16, "3m")]
    import json

    assert len(json.loads((tmp_path / "results" / "results.json").read_text())["runs"]) == 4
