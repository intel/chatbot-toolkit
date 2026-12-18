# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import argparse
import ast
import csv
import itertools
import json
import logging
import signal
from contextlib import contextmanager
from pathlib import Path

import allure
import pytest
import yaml

from tests.e2e.benchmarks.chatqna.pysweep import pysweep_bench as psb
from tests.e2e.benchmarks.chatqna.pysweep.cluster import deployment
from tests.e2e.benchmarks.chatqna.pysweep.cluster.deployment import DeploymentConfig
from tests.e2e.benchmarks.chatqna.pysweep.properties.base import (
    Plane,
    Property,
    PropertyApplyError,
    PropertyReadError,
)
from tests.e2e.benchmarks.chatqna.pysweep.client_args import BenchmarkClientArgs
from tests.e2e.benchmarks.chatqna.pysweep import results
from tests.e2e.benchmarks.chatqna.pysweep.config import PropertySetting, load_config
from tests.e2e.benchmarks.chatqna.pysweep.properties.max_tokens import MaxNewTokens
from tests.e2e.benchmarks.chatqna.pysweep.cluster.served_model import ServedModel
from tests.e2e.benchmarks.chatqna.pysweep.cluster.served_tokenizer import ServedTokenizer

# question_file must exist (relative to pysweep_bench.py): main() runs preflight, which stats it.
CLIENT = {
    "question_file": "../questions-short.csv",
    "concurrency": 4,
    "duration": "3m",
    "worker_startup_delay": "0s",
    "failures_allowed": 200,
    "input_tokens": 128,
    "warmup_requests": 1,
    "processes": 0,
    "ramp": "2s",
}


COMMIT = {
    "sha": "0123456789abcdef0123456789abcdef01234567",
    "datetime": "2026-11-25T18:02:44+01:00",
    "author": "A. Author",
    "description": "feat: something",
    "branch": "kkurzacz/pysweep-core",
}
HARDWARE = {
    "nodes": ["node-1"],
    "cpu": {"vendor": "Intel", "model": "Intel(R) Xeon(R) Platinum 8468H", "family": "SPR", "model_id": 143,
            "sockets": 2, "cores": 96, "threads": 192, "numa_nodes": 2, "amx": True},
    "memory_gib": 2011,
    "os": "Ubuntu 24.10",
    "kernel": "6.11.0",
    "kubernetes": "v1.35.4",
}
METADATA = {"commit_info": COMMIT, "hardware": HARDWARE}


SERVED_TOKENIZER = ServedTokenizer(Path("served/model"), "served", "0" * 64)

DEPLOYMENT = DeploymentConfig(
    "box.example", False,
    {"base_domain_name": "cluster", "edp_enabled": "cluster"},
)


@contextmanager
def _no_runtime_restore(config, fingerprint_client):
    yield psb.RestoreOutcome()


@pytest.fixture(autouse=True)
def _committed_checkout(monkeypatch):
    # CI checks out without git, so no test may depend on the real repository.
    monkeypatch.setattr(psb, "collect_metadata", lambda: json.loads(json.dumps(METADATA)))
    monkeypatch.setattr(psb, "edp_enabled", lambda: False)
    # No cluster in unit tests: discovery, the token check and the runtime restore have their own tests.
    monkeypatch.setattr(deployment, "deployment_config", lambda: DEPLOYMENT)
    monkeypatch.setattr(psb, "credentials_verify", lambda benchmark_args: None)
    monkeypatch.setattr(psb, "runtime_settings_restored", _no_runtime_restore)
    # The warm-up changes the call and token counts; test_warmup_unit.py covers it.
    monkeypatch.setattr(psb, "warm_up", lambda *args, **kwargs: None)
    monkeypatch.setattr(psb, "provisioned_workers", lambda config, run_config: config.max_concurrency())


def _sweep(**sections):
    return {"client": dict(CLIENT), **sections}


def _client(**overrides):
    return {"client": {**CLIENT, **overrides}}


def _parse_benchmark_argv(argv):
    """Parse argv with a parser rebuilt from ``benchmark.parse_args``'s source."""
    source = (
        Path(__file__).resolve().parents[3] / "e2e/benchmarks/chatqna/benchmark.py"
    ).read_text()
    tree = ast.parse(source)
    func = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "parse_args"
    )
    parser = argparse.ArgumentParser()
    for node in ast.walk(func):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_argument"
        ):
            continue
        flag = node.args[0].value
        kwargs = {kw.arg: kw.value for kw in node.keywords}
        arg_type = {"int": int, "str": str}[kwargs["type"].id]
        default = ast.literal_eval(kwargs["default"]) if "default" in kwargs else None
        parser.add_argument(flag, type=arg_type, default=default)
    return parser.parse_args(argv)


class FakeFingerprintClient:
    """In-memory FingerprintClient that applies writes; the component name is ignored."""

    def __init__(self, initial=999):
        self.params = {"max_new_tokens": initial}

    def read_values(self, component):
        return dict(self.params)

    def change_arguments(self, body):
        for entry in body:
            self.params.update(entry["data"])


class IgnoringClient(FakeFingerprintClient):
    """Client whose writes never take effect (simulates a non-converging plane)."""

    def change_arguments(self, body):
        pass


@allure.feature("pysweep")
def test_parse_args_splits_benchmark_args_after_double_dash():
    args = psb.parse_args(["--sweep", "s.yaml", "--", "-s", "http://x", "-c", "32"])
    assert args.sweep == "s.yaml"
    assert args.benchmark_args == ["-s", "http://x", "-c", "32"]


@allure.feature("pysweep")
def test_parse_args_without_benchmark_args():
    args = psb.parse_args(["--sweep", "s.yaml"])
    assert args.benchmark_args == []


@allure.feature("pysweep")
def test_parse_args_run_config_is_optional():
    assert psb.parse_args(["--sweep", "s.yaml"]).config is None
    args = psb.parse_args(["--sweep", "s.yaml", "--config", "c.yaml"])
    assert (args.sweep, args.config) == ("s.yaml", "c.yaml")


@allure.feature("pysweep")
def test_build_property_dispatches_runtime_api_to_fingerprint_client():
    cfg = load_config(_sweep(llms={"max_new_tokens": 128}))
    setting = cfg.deployment_combinations()[0][0]
    prop = psb.build_property(setting, FakeFingerprintClient())
    assert isinstance(prop, MaxNewTokens)


@allure.feature("pysweep")
def test_build_property_dispatches_k8s_plane_without_fingerprint_client():

    class _K8sKnob(Property):
        plane = Plane.K8S_SPEC

        def __init__(self):
            pass

        def read(self):
            return None

        def apply(self, desired):
            pass

    setting = PropertySetting(path="fake.knob", property_cls=_K8sKnob, value=1)
    assert isinstance(psb.build_property(setting, FakeFingerprintClient()), _K8sKnob)


@allure.feature("pysweep")
def test_apply_combination_reports_unestablishable_state_as_sweep_error(monkeypatch):
    cfg = load_config(_sweep(llms={"max_new_tokens": 128}))

    def refuse(self, desired):
        raise PropertyApplyError("value rejected")

    monkeypatch.setattr(MaxNewTokens, "apply", refuse)
    with pytest.raises(psb.SweepError, match="llms.max_new_tokens"):
        psb.apply_combination(cfg.deployment_combinations()[0], FakeFingerprintClient())


@allure.feature("pysweep")
def test_apply_combination_reports_failed_convergence_as_sweep_error(monkeypatch):
    cfg = load_config(_sweep(llms={"max_new_tokens": 128}))
    monkeypatch.setattr(MaxNewTokens, "apply", lambda self, desired: None)

    def never_ready(self, desired, timeout=None):
        raise PropertyApplyError("did not converge")

    monkeypatch.setattr(MaxNewTokens, "wait_until_ready", never_ready)
    with pytest.raises(psb.SweepError, match="llms.max_new_tokens"):
        psb.apply_combination(cfg.deployment_combinations()[0], FakeFingerprintClient())


@allure.feature("pysweep")
def test_apply_combination_applies_and_snapshots_observed():
    cfg = load_config(_sweep(llms={"max_new_tokens": [128, 256]}))
    client = FakeFingerprintClient()
    snapshots = [psb.apply_combination(c, client) for c in cfg.deployment_combinations()]
    assert snapshots == [
        {"llms.max_new_tokens": 128},
        {"llms.max_new_tokens": 256},
    ]


@allure.feature("pysweep")
def test_apply_combination_raises_when_not_converged():
    cfg = load_config(_sweep(llms={"max_new_tokens": 128}))
    with pytest.raises(psb.SweepError):
        psb.apply_combination(cfg.deployment_combinations()[0], IgnoringClient())


@allure.feature("pysweep")
def test_combination_slug_is_unique_per_combination():
    cfg = load_config(_sweep(llms={"max_new_tokens": [128, 256]}))
    slugs = [psb.combination_slug(c) for c in cfg.deployment_combinations()]
    assert slugs == ["max_new_tokens-128", "max_new_tokens-256"]
    assert len(set(slugs)) == len(slugs)


class FakeBenchmark:
    """Stand-in for the benchmark module that records each invocation."""

    def __init__(self, rows=1):
        self.calls = []
        self._rows = rows

    parse_args = staticmethod(lambda argv: _parse_benchmark_argv(argv))

    def run_benchmark(self, args, output_file=None):
        self.calls.append((args, output_file))
        if self._rows:
            Path(output_file).write_text("128,128,0.8,6.9,,200\n" * self._rows)
        return 0, output_file


@allure.feature("pysweep")
def test_client_combination_renders_to_benchmark_argv():
    """``-m`` is absent: the runner appends it from the served model."""
    cfg = load_config(_client(concurrency=16))
    argv = BenchmarkClientArgs.from_settings(cfg.client_combinations()[0]).to_argv()
    # The declared path verbatim; anchoring happens later, at the argv boundary.
    assert argv == [
        "-f", "../questions-short.csv",
        "-c", "16",
        "-d", "3m",
        "-u", "0s",
        "-e", "200",
        "-x", "128",
        "-w", "1",
        "-p", "0",
        "--ramp", "2s",
    ]


@allure.feature("pysweep")
def test_rendered_argv_is_accepted_by_benchmark_parse_args():
    """Values rendered through ``str`` must round-trip to benchmark.py's declared types."""
    cfg = load_config(_client(concurrency=16, input_tokens=0))
    argv = BenchmarkClientArgs.from_settings(cfg.client_combinations()[0]).to_argv()
    parsed = _parse_benchmark_argv(argv)
    assert (parsed.c, parsed.d, parsed.x, parsed.f) == (16, "3m", 0, "../questions-short.csv")
    assert (parsed.p, parsed.ramp) == (0, "2s")
    assert (parsed.e, parsed.w, parsed.u) == (200, 1, "0s")


@allure.feature("pysweep")
def test_client_knobs_vary_innermost(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(
        {"client": {**CLIENT, "concurrency": [1, 16]}, "llms": {"max_new_tokens": [128, 256]}}
    )
    fake = FakeBenchmark()
    applied = []

    run_config = psb.load_run_config({})
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)

    def record_apply(combination, client):
        applied.append(tuple(s.value for s in combination))
        return {s.path: s.value for s in combination}

    monkeypatch.setattr(psb, "apply_combination", record_apply)
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", _passthrough_provision)
    _install_fake_benchmark(monkeypatch, fake)

    assert psb.main(["--sweep", "ignored.yaml"]) == 0

    assert applied == [(128,), (256,)]
    assert [args.c for args, _ in fake.calls] == [1, 16, 1, 16]
    assert [args.d for args, _ in fake.calls] == ["3m"] * 4
    # The derived tokenizer reaches every run, though no config declares it.
    assert [args.m for args, _ in fake.calls] == ["served/model"] * 4


@allure.feature("pysweep")
def test_sweep_writes_one_summary_row_per_run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(
        {"client": {**CLIENT, "concurrency": [1, 16]}, "llms": {"max_new_tokens": [128, 256]}}
    )
    fake = FakeBenchmark(rows=2)

    run_config = psb.load_run_config({})
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(
        psb, "apply_combination", lambda combination, client: {s.path: s.value for s in combination}
    )
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", _passthrough_provision)
    _install_fake_benchmark(monkeypatch, fake)

    assert psb.main(["--sweep", "ignored.yaml", "--summaries", "out"]) == 0

    summary_file = tmp_path / "out" / results.SUMMARY_FILE_NAME
    rows = list(csv.DictReader(summary_file.open()))
    assert len(rows) == 4
    assert [
        (r["settings.observed.llms.max_new_tokens"], r["settings.requested.client.concurrency"])
        for r in rows
    ] == [("128", "1"), ("128", "16"), ("256", "1"), ("256", "16")]
    assert [r["run.index"] for r in rows] == ["1.1", "1.2", "2.1", "2.2"]
    assert {r["settings.requested.client.duration"] for r in rows} == {"3m"}
    # FakeBenchmark writes 128,128,0.8,6.9,,200 twice per run.
    assert {r["results.requests.ok"] for r in rows} == {"2"}
    assert {r["results.ttft_s.mean"] for r in rows} == {"0.8"}
    assert {r["results.tpot_s.mean"] for r in rows} == {str(round((6.9 - 0.8) / 127, 6))}
    assert {r["settings.observed.client.tokenizer"] for r in rows} == {SERVED_TOKENIZER.label}
    assert {r["metadata.commit_info.sha"] for r in rows} == {COMMIT["sha"]}
    assert {r["metadata.hardware.cpu.family"] for r in rows} == {"SPR"}
    assert {r["metadata.hardware.nodes"] for r in rows} == {"node-1"}
    # Relative to the summary, so the directory can be copied off the host intact.
    pointers = [r["run.result_file"] for r in rows]
    assert all(not Path(p).is_absolute() for p in pointers)
    assert all((summary_file.parent / p).exists() for p in pointers)
    assert {Path(p).parent.name for p in pointers} == {results.PER_CASE_DIR_NAME}

    document = json.loads((tmp_path / "out" / results.RESULTS_FILE_NAME).read_text())
    assert document["schema_version"] == results.SCHEMA_VERSION
    assert document["metadata"] == {**METADATA, "deployment": DEPLOYMENT.provenance()}
    assert [run["run"]["index"] for run in document["runs"]] == ["1.1", "1.2", "2.1", "2.2"]
    requested = document["runs"][0]["settings"]["requested"]
    assert requested["llms"] == {"max_new_tokens": 128}
    assert requested["client"]["concurrency"] == 1
    assert "tokenizer" not in requested["client"]


@allure.feature("pysweep")
def test_the_previous_sweeps_results_are_gone_before_this_one_starts(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(_client())
    stale = tmp_path / "out" / results.PER_CASE_DIR_NAME / "bench_from_last_week.result.csv"
    stale.parent.mkdir(parents=True)
    stale.write_text("128,128,9.9,99.9,,200\n")

    run_config = psb.load_run_config({})
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(psb, "apply_combination", lambda c, f: {})
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", _passthrough_provision)
    _install_fake_benchmark(monkeypatch, FakeBenchmark())

    assert psb.main(["--sweep", "ignored.yaml", "--summaries", "out"]) == 0

    assert not stale.exists()
    assert [p.name for p in stale.parent.iterdir()] == ["bench_single.result.csv"]


def _passthrough_provision(benchmark_args, workers=1):
    """provision_benchmark_target without a cluster."""
    from contextlib import contextmanager

    @contextmanager
    def cm():
        yield list(benchmark_args) + ["-s", "http://127.0.0.1:1/api", "-b", "uat.txt"]

    return cm()


def _install_fake_benchmark(monkeypatch, fake):
    monkeypatch.setattr(psb, "benchmark", fake)


@allure.feature("pysweep")
def test_result_file_names_are_unique_per_run():
    cfg = load_config(
        {"client": {**CLIENT, "concurrency": [1, 16]}, "llms": {"max_new_tokens": [128, 256]}}
    )
    varying = cfg.varying_paths()
    names = [
        psb.result_file_name(c, cc, only=varying)
        for c in cfg.deployment_combinations()
        for cc in cfg.client_combinations()
    ]
    assert names == [
        "bench_max_new_tokens-128_concurrency-1.result.csv",
        "bench_max_new_tokens-128_concurrency-16.result.csv",
        "bench_max_new_tokens-256_concurrency-1.result.csv",
        "bench_max_new_tokens-256_concurrency-16.result.csv",
    ]
    assert len(set(names)) == len(names)


@allure.feature("pysweep")
def test_result_file_name_omits_constant_knobs():
    cfg = load_config(_client(concurrency=[1, 16]))
    name = psb.result_file_name((), cfg.client_combinations()[0], only=cfg.varying_paths())
    assert name == "bench_concurrency-1.result.csv"


@allure.feature("pysweep")
def test_result_file_name_stays_within_the_filesystem_limit():
    """Naming every declared knob would overflow the 255-byte filename limit."""
    cfg = load_config(
        {
            "client": {
                **CLIENT,
                "concurrency": [1, 16],
                "question_file": (
                    "datasets/pubmed/long-form/2026-01/reviewed/"
                    "questions-pubmed-long-form-with-reference-answers-and-citations-2026-01.csv"
                ),
            },
            "llms": {"max_new_tokens": [128, 256]},
        }
    )
    combination = cfg.deployment_combinations()[0]
    client_combination = cfg.client_combinations()[0]

    assert len(Path(psb.result_file_name(combination, client_combination)).name) > 255
    filtered = psb.result_file_name(combination, client_combination, only=cfg.varying_paths())
    assert len(Path(filtered).name) <= 255
    # The shipped example must also be nameable.
    example = (
        Path(__file__).resolve().parents[3]
        / "e2e/benchmarks/chatqna/pysweep/configs/sweep.yaml"
    )
    shipped = load_config(example)
    for combo in shipped.deployment_combinations():
        for client_combo in shipped.client_combinations():
            name = psb.result_file_name(combo, client_combo, only=shipped.varying_paths())
            assert len(Path(name).name) <= 255


@allure.feature("pysweep")
def test_result_file_name_falls_back_when_nothing_varies():
    cfg = load_config(_client())
    name = psb.result_file_name((), cfg.client_combinations()[0], only=cfg.varying_paths())
    assert name == "bench_single.result.csv"


@allure.feature("pysweep")
def test_the_tokenizer_is_copied_from_the_observed_model_server(monkeypatch, tmp_path):
    monkeypatch.setattr(ServedModel, "read", lambda self: "llama3-8b-awq")
    monkeypatch.setattr(psb, "fetch_tokenizer", lambda model, workdir: (model, workdir))
    assert psb.resolve_tokenizer(tmp_path) == ("llama3-8b-awq", tmp_path)


@allure.feature("pysweep")
def test_unreadable_model_aborts_rather_than_guessing_a_tokenizer(monkeypatch, tmp_path):
    def unreadable(self):
        raise PropertyReadError("no llm-usvc pods")

    monkeypatch.setattr(ServedModel, "read", unreadable)
    with pytest.raises(psb.SweepError, match="served model"):
        psb.resolve_tokenizer(tmp_path)


@allure.feature("pysweep")
def test_a_tokenizer_that_cannot_be_copied_aborts(monkeypatch, tmp_path):
    def uncopyable(model, workdir):
        raise psb.TokenizerError("no tokenizer_config.json")

    monkeypatch.setattr(ServedModel, "read", lambda self: "llama3-8b-awq")
    monkeypatch.setattr(psb, "fetch_tokenizer", uncopyable)
    with pytest.raises(psb.SweepError, match="'llama3-8b-awq'.*tokenizer_config.json"):
        psb.resolve_tokenizer(tmp_path)


@allure.feature("pysweep")
def test_forwarded_tokenizer_flag_is_refused():
    cfg = load_config(_client())
    with pytest.raises(psb.SweepError, match=r"-m"):
        psb.resolve_benchmark_argv(cfg, ["-m", "nomic-ai/nomic-embed-text-v1"])


@allure.feature("pysweep")
def test_forwarded_flag_that_the_config_declares_is_refused():
    cfg = load_config(_client(concurrency=[1, 16]))
    with pytest.raises(psb.SweepError, match=r"-c"):
        psb.resolve_benchmark_argv(cfg, ["-c", "8"])


@allure.feature("pysweep")
def test_forwarded_server_is_allowed_when_the_config_omits_it():
    cfg = load_config(_client())
    assert psb.resolve_benchmark_argv(cfg, ["-s", "https://erag.com/api/v1/chatqna"]) == [
        "-s", "https://erag.com/api/v1/chatqna",
    ]


@allure.feature("pysweep")
def test_config_declared_server_and_bearer_reach_benchmark():
    """Declared connection settings also suppress auto-provisioning."""
    cfg = load_config(_client(server="https://erag.com/api/v1/chatqna", bearer_file="uat.txt"))
    argv = psb.resolve_benchmark_argv(cfg, [])
    assert argv == ["-s", "https://erag.com/api/v1/chatqna", "-b", "uat.txt"]
    with psb.provision_benchmark_target(argv) as provisioned:
        assert provisioned == argv


@allure.feature("pysweep")
def test_count_result_rows_counts_and_tolerates_missing(tmp_path):
    assert psb.count_result_rows(tmp_path / "nope.csv") == 0
    csv_file = tmp_path / "r.csv"
    csv_file.write_text("128,128,0.8,6.9,,200\n128,128,1.2,7.1,,200\n")
    assert psb.count_result_rows(csv_file) == 2


@allure.feature("pysweep")
def _fake_keycloak(monkeypatch, domain="box.example"):
    """Point provisioning at a fake deployment whose every token mint differs."""
    from tests.e2e.benchmarks.chatqna.pysweep.cluster import auth

    minted = itertools.count(1)

    # Like the real property, each read is a new grant and yields a fresh token.
    class _Helper:
        @property
        def access_token(self):
            return f"token-{next(minted)}"

    monkeypatch.setattr(deployment, "deployment_config",
                        lambda: DeploymentConfig(domain, False, {}))
    monkeypatch.setattr(auth, "keycloak_helper", _Helper)

    # Record the lifespan override instead of calling the Keycloak admin API.
    lifespan_calls = []

    @contextmanager
    def _lifespan(helper, seconds=auth.SWEEP_TOKEN_LIFESPAN_S):
        lifespan_calls.append(("set", seconds))
        try:
            yield
        finally:
            lifespan_calls.append(("restored", seconds))

    monkeypatch.setattr(auth, "client_token_lifespan", _lifespan)
    return lifespan_calls


@allure.feature("pysweep")
def test_provision_defaults_to_the_deployments_chatqna_endpoint(monkeypatch):
    _fake_keycloak(monkeypatch)
    with psb.provision_benchmark_target([]) as args:
        assert args[args.index("-s") + 1] == "https://box.example/api/v1/chatqna"


@allure.feature("pysweep")
def test_provision_mints_one_distinct_token_per_worker(monkeypatch):
    """Distinct because APISIX rate-limits per Authorization header value."""
    _fake_keycloak(monkeypatch)
    with psb.provision_benchmark_target([], workers=8) as args:
        lines = Path(args[args.index("-b") + 1]).read_text().splitlines()
        assert len(lines) == 8
        assert len(set(lines)) == 8, "workers must not share a rate-limit bucket"
        assert all(line for line in lines), "an empty line makes that worker quit"


@allure.feature("pysweep")
def test_provision_refresh_mints_new_tokens_benchmark_can_see(monkeypatch):
    _fake_keycloak(monkeypatch)
    with psb.provision_benchmark_target([], workers=2) as args:
        bearer = args[args.index("-b") + 1]
        first = psb.benchmark.read_bearers(bearer, 2)
        args.refresh()
        second = psb.benchmark.read_bearers(bearer, 2)
    assert all(first) and all(second)
    assert not set(first) & set(second), "a refresh must hand out new tokens"


@allure.feature("pysweep")
def test_provision_lengthens_tokens_for_the_sweep_and_restores(monkeypatch):
    calls = _fake_keycloak(monkeypatch)
    with psb.provision_benchmark_target([], workers=1):
        assert calls == [("set", 3600)]
    assert calls == [("set", 3600), ("restored", 3600)]


@allure.feature("pysweep")
def test_a_supplied_bearer_is_neither_refreshed_nor_lengthened(monkeypatch, tmp_path):
    calls = _fake_keycloak(monkeypatch)
    uat = tmp_path / "uat.txt"
    uat.write_text("real-token\n")
    with psb.provision_benchmark_target(["-b", str(uat)]) as args:
        args.refresh()
    assert uat.read_text() == "real-token\n"
    assert calls == []


@allure.feature("pysweep")
def test_main_refreshes_tokens_before_every_run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(
        {"client": {**CLIENT, "concurrency": [1, 16]}, "llms": {"max_new_tokens": [128, 256]}}
    )
    events = []

    class _RecordingBenchmark(FakeBenchmark):
        def run_benchmark(self, args, output_file=None):
            events.append("run")
            return super().run_benchmark(args, output_file=output_file)

    @contextmanager
    def _provision(benchmark_args, workers=1):
        yield psb.ProvisionedArgv(
            list(benchmark_args) + ["-s", "http://127.0.0.1:1/api", "-b", "uat.txt"],
            refresh=lambda: events.append("refresh"),
        )

    run_config = psb.load_run_config({})
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(
        psb, "apply_combination", lambda combination, client: {s.path: s.value for s in combination}
    )
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", _provision)
    _install_fake_benchmark(monkeypatch, _RecordingBenchmark(rows=1))

    assert psb.main(["--sweep", "ignored.yaml", "--summaries", "out"]) == 0
    assert events == ["refresh", "run"] * 4


@allure.feature("pysweep")
def test_configure_kubernetes_client_logs_quiets_httpx():
    """kr8s/httpx loggers drop INFO but keep warnings; asyncio gains the noise filter."""
    levels = {n: logging.getLogger(n).level for n in psb.KUBERNETES_CLIENT_LOGGERS}
    asyncio_log = logging.getLogger("asyncio")
    installed = list(asyncio_log.filters)
    try:
        psb.configure_kubernetes_client_logs(enabled=False)
        for name in psb.KUBERNETES_CLIENT_LOGGERS:
            log = logging.getLogger(name)
            assert not log.isEnabledFor(logging.INFO)
            assert log.isEnabledFor(logging.WARNING)
        assert asyncio_log.isEnabledFor(logging.ERROR)
        assert any(
            isinstance(f, psb._DropPortForwardTeardownNoise) for f in asyncio_log.filters
        )
    finally:
        for name, level in levels.items():
            logging.getLogger(name).setLevel(level)
        asyncio_log.filters = installed


@allure.feature("pysweep")
def test_kubernetes_client_log_filter_drops_only_teardown_noise():
    log_filter = psb._DropPortForwardTeardownNoise()

    def record(msg, exc=None):
        rec = logging.LogRecord("asyncio", logging.ERROR, __file__, 1, msg, (), None)
        if exc is not None:
            rec.exc_info = (type(exc), exc, None)
        return rec

    assert not log_filter.filter(record("Unhandled exception in client_connected_cb"))
    assert not log_filter.filter(record("boom", ConnectionResetError("Connection lost")))
    assert log_filter.filter(record("Task exception was never retrieved"))


@allure.feature("pysweep")
def test_configure_kubernetes_client_logs_enabled_is_a_noop():
    levels = {n: logging.getLogger(n).level for n in psb.KUBERNETES_CLIENT_LOGGERS}
    psb.configure_kubernetes_client_logs(enabled=True)
    assert {n: logging.getLogger(n).level for n in psb.KUBERNETES_CLIENT_LOGGERS} == levels


@allure.feature("pysweep")
def test_provision_preserves_caller_supplied_server_and_bearer(tmp_path):
    uat = tmp_path / "uat.txt"
    uat.write_text("real-token\n")
    original = ["-s", "https://erag.com/api/v1/chatqna", "-b", str(uat), "-c", "8"]
    with psb.provision_benchmark_target(list(original)) as args:
        assert args == original


# benchmark.py opens question_file with a bare open(), i.e. relative to its CWD.


@allure.feature("pysweep")
def test_question_file_resolves_against_pysweep_dir_not_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    resolved = psb.resolve_question_file("../questions-short.csv")

    assert resolved.is_absolute()
    assert resolved == (psb.PYSWEEP_DIR / ".." / "questions-short.csv")
    assert resolved.resolve().is_file()


@allure.feature("pysweep")
def test_question_file_absolute_path_is_untouched(tmp_path):
    corpus = tmp_path / "questions.csv"
    corpus.write_text("q\n")
    assert psb.resolve_question_file(str(corpus)) == corpus


@allure.feature("pysweep")
def test_preflight_accepts_the_shipped_example_config(monkeypatch):
    monkeypatch.setattr(psb, "edp_enabled", lambda: True)
    # Its llms.model check needs the deployment's catalog and model-manager.
    monkeypatch.setattr(psb, "llm_model_verify", lambda config: None)
    example = psb.PYSWEEP_DIR / "configs" / "sweep.yaml"
    psb.preflight_check(load_config(example))


@allure.feature("pysweep")
def test_preflight_rejects_a_missing_question_file():
    cfg = load_config(_client(question_file="../no-such-corpus.csv"))
    with pytest.raises(psb.PreflightError, match="no-such-corpus.csv"):
        psb.preflight_check(cfg)


@allure.feature("pysweep")
def test_preflight_error_names_the_resolved_path_and_the_anchor():
    cfg = load_config(_client(question_file="questions-short.csv"))  # missing '../'
    with pytest.raises(psb.PreflightError) as excinfo:
        psb.preflight_check(cfg)

    message = str(excinfo.value)
    assert str(psb.PYSWEEP_DIR) in message
    assert "not the current directory" in message


@allure.feature("pysweep")
def test_preflight_checks_every_declared_corpus_not_just_the_first():
    cfg = load_config(_client(question_file=["../questions-short.csv", "../gone.csv"]))
    with pytest.raises(psb.PreflightError, match="gone.csv"):
        psb.preflight_check(cfg)


@allure.feature("pysweep")
def test_preflight_error_is_a_sweep_error():
    assert issubclass(psb.PreflightError, psb.SweepError)


@allure.feature("pysweep")
def test_preflight_runs_before_anything_is_applied(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = load_config({"client": {**CLIENT, "question_file": "../gone.csv"}})
    applied = []

    run_config = psb.load_run_config({})
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(psb, "apply_combination", lambda c, f: applied.append(c) or {})
    monkeypatch.setattr(psb, "provision_benchmark_target", _passthrough_provision)

    assert psb.main(["--sweep", "ignored.yaml"]) == psb.PREFLIGHT_FAILED
    assert applied == []


@allure.feature("pysweep")
def test_a_failed_preflight_logs_only_its_message(monkeypatch, caplog):
    def failing(*args):
        raise psb.PreflightError("Keycloak: cannot get a user token") from RuntimeError("deep cause")

    monkeypatch.setattr(psb, "load_config", lambda _: load_config(_client()))
    monkeypatch.setattr(psb, "preflight_check", failing)
    with caplog.at_level("ERROR"):
        assert psb.main(["--sweep", "ignored.yaml"]) == psb.PREFLIGHT_FAILED
    [record] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert record.getMessage() == "Preflight failed, nothing was changed: Keycloak: cannot get a user token"
    assert record.exc_info is None


@allure.feature("pysweep")
def test_benchmark_receives_the_resolved_absolute_question_file(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(_client())
    fake = FakeBenchmark()

    run_config = psb.load_run_config({})
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(psb, "apply_combination", lambda c, f: {})
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", _passthrough_provision)
    _install_fake_benchmark(monkeypatch, fake)

    assert psb.main(["--sweep", "ignored.yaml"]) == 0

    (args, _), = fake.calls
    assert Path(args.f).is_absolute()
    assert Path(args.f).is_file()


@allure.feature("pysweep")
def test_summary_records_the_declared_path_not_the_resolved_one(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(_client())
    fake = FakeBenchmark()

    run_config = psb.load_run_config({})
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(psb, "apply_combination", lambda c, f: {})
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", _passthrough_provision)
    _install_fake_benchmark(monkeypatch, fake)

    assert psb.main(["--sweep", "ignored.yaml"]) == 0

    summary = tmp_path / results.DEFAULT_SUMMARIES_DIR / results.SUMMARY_FILE_NAME
    rows = list(csv.DictReader(summary.read_text().splitlines()))
    assert rows[0]["settings.requested.client.question_file"] == "../questions-short.csv"


@allure.feature("pysweep")
def test_preflight_returns_the_commit_the_results_are_attributed_to():
    assert psb.preflight_check(load_config(_client())) == {**METADATA, "deployment": DEPLOYMENT.provenance()}


@allure.feature("pysweep")
def test_preflight_fails_when_any_metadata_is_missing(monkeypatch):
    def unreadable():
        raise psb.MetadataError("hardware: No running model-server pod")

    monkeypatch.setattr(psb, "collect_metadata", unreadable)
    with pytest.raises(psb.PreflightError, match="metadata: hardware: No running model-server pod"):
        psb.preflight_check(load_config(_client()))


@allure.feature("pysweep")
def test_metadata_off_collects_and_checks_nothing(monkeypatch):
    monkeypatch.setattr(psb, "collect_metadata", lambda: pytest.fail("metadata collected"))
    assert psb.preflight_check(load_config(_client()), metadata=False) is None


@allure.feature("pysweep")
def test_pre_bench_runs_once_before_the_summaries_and_runs_record_the_observed_edp(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = load_config({
        **_client(concurrency=[1, 16]),
        "pre_bench": {"edp": {"vector_db": {"num_vectors": 50000}}},
    })
    events = []

    class _RecordingBenchmark(FakeBenchmark):
        def run_benchmark(self, args, output_file=None):
            events.append("run")
            return super().run_benchmark(args, output_file=output_file)

    real_prepare = psb.prepare_summaries_dir
    run_config = psb.load_run_config({})
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    edp = object()
    monkeypatch.setattr(psb, "edp_enabled", lambda: True)
    monkeypatch.setattr(psb, "edp_client", lambda: edp)
    monkeypatch.setattr(psb, "observed_settings", lambda client: {"edp.vector_db.num_vectors": 55312})
    monkeypatch.setattr(psb, "run_pre_bench", lambda settings, client: events.append(("pre_bench", settings, client is edp)))
    monkeypatch.setattr(psb, "prepare_summaries_dir", lambda root: events.append("summaries") or real_prepare(root))
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(psb, "apply_combination", lambda c, f: {})
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", _passthrough_provision)
    _install_fake_benchmark(monkeypatch, _RecordingBenchmark())

    assert psb.main(["--sweep", "ignored.yaml", "--summaries", "out"]) == 0

    assert events == [("pre_bench", {"edp.vector_db.num_vectors": 50000}, True), "summaries", "run", "run"]
    document = json.loads((tmp_path / "out" / results.RESULTS_FILE_NAME).read_text())
    assert {run["settings"]["requested"]["edp"]["vector_db"]["num_vectors"] for run in document["runs"]} == {50000}
    assert {run["settings"]["observed"]["edp"]["vector_db"]["num_vectors"] for run in document["runs"]} == {55312}


@allure.feature("pysweep")
def test_preflight_fails_when_a_seed_input_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(psb, "edp_enabled", lambda: True)
    monkeypatch.setattr(psb.seed, "WIKIPARSE", tmp_path / "missing.py")
    cfg = load_config({**_client(), "pre_bench": {"edp": {"vector_db": {"num_vectors": 1}}}})
    with pytest.raises(psb.PreflightError, match="missing.py"):
        psb.preflight_check(cfg)


@allure.feature("pysweep")
def test_seeding_without_edp_fails_the_preflight():
    cfg = load_config({**_client(), "pre_bench": {"edp": {"vector_db": {"num_vectors": 1}}}})
    with pytest.raises(psb.PreflightError, match="needs EDP"):
        psb.preflight_check(cfg)


@allure.feature("pysweep")
def test_runs_record_no_edp_settings_without_edp(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    run_config = psb.load_run_config({})
    cfg = load_config(_client())
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(psb, "apply_combination", lambda c, f: {})
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", _passthrough_provision)
    _install_fake_benchmark(monkeypatch, FakeBenchmark())

    assert psb.main(["--sweep", "ignored.yaml", "--summaries", "out"]) == 0
    document = json.loads((tmp_path / "out" / results.RESULTS_FILE_NAME).read_text())
    assert "edp" not in document["runs"][0]["settings"]["requested"]
    assert "edp" not in document["runs"][0]["settings"]["observed"]


@allure.feature("pysweep")
def test_each_run_logs_its_record_as_yaml(monkeypatch, tmp_path, caplog):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(_client())
    run_config = psb.load_run_config({})
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(psb, "apply_combination", lambda c, f: {})
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", _passthrough_provision)
    _install_fake_benchmark(monkeypatch, FakeBenchmark())

    with caplog.at_level(logging.INFO, logger=psb.logger.name):
        assert psb.main(["--sweep", "ignored.yaml", "--summaries", "out"]) == 0

    (message,) = [r.getMessage() for r in caplog.records if " record:\n" in r.getMessage()]
    logged = yaml.safe_load(message.split(" record:\n", 1)[1])
    document = json.loads((tmp_path / "out" / results.RESULTS_FILE_NAME).read_text())
    assert logged == document["runs"][0]
    assert list(logged) == ["run", "settings", "results"]


@allure.feature("pysweep")
def test_preflight_runs_once_for_the_whole_sweep(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    corpus = tmp_path / "questions.csv"
    corpus.write_text("q\n")
    cfg = load_config(_client(question_file=str(corpus), concurrency=[1, 16]))
    fake = FakeBenchmark()

    calls = []

    def counting_preflight(config, metadata=True, benchmark_args=()):
        calls.append(len(fake.calls))
        return METADATA

    run_config = psb.load_run_config({})
    monkeypatch.setattr(psb, "preflight_check", counting_preflight)
    monkeypatch.setattr(psb, "load_config", lambda _: cfg)
    monkeypatch.setattr(psb, "load_run_config", lambda _: run_config)
    monkeypatch.setattr(psb, "FingerprintClient", lambda transport: None)
    monkeypatch.setattr(psb, "default_transport", lambda: None)
    monkeypatch.setattr(psb, "apply_combination", lambda c, f: {})
    monkeypatch.setattr(psb, "resolve_tokenizer", lambda workdir: SERVED_TOKENIZER)
    monkeypatch.setattr(psb, "provision_benchmark_target", _passthrough_provision)
    _install_fake_benchmark(monkeypatch, fake)

    assert psb.main(["--sweep", "ignored.yaml"]) == 0

    assert calls == [0]
    assert len(fake.calls) == 2


@allure.feature("pysweep")
def test_preflight_runs_the_corpus_check(monkeypatch):
    called = []
    monkeypatch.setattr(psb, "question_file_verify", lambda config: called.append("corpus"))

    psb.preflight_check(load_config(_client()))

    assert called == ["corpus"]


@allure.feature("pysweep")
def test_format_settings_yaml_nests_dotted_paths_with_four_spaces():
    block = psb.format_settings_yaml({"client.concurrency": 16, "client.duration": "3m"})
    assert block == "client:\n    concurrency: 16\n    duration: 3m"


@allure.feature("pysweep")
def test_format_settings_yaml_groups_sections_and_keeps_kpis_top_level():
    """Sections keep the caller's order rather than being sorted."""
    block = psb.format_settings_yaml(
        {
            "llms.max_new_tokens": 1024,
            "retriever.k": 5,
            "reranker.top_n": 3,
            "client.concurrency": 128,
            "requests": 3225,
            "error": 0,
        }
    )
    assert block.splitlines() == [
        "llms:",
        "    max_new_tokens: 1024",
        "retriever:",
        "    k: 5",
        "reranker:",
        "    top_n: 3",
        "client:",
        "    concurrency: 128",
        "requests: 3225",
        "error: 0",
    ]


@allure.feature("pysweep")
def test_format_settings_yaml_is_empty_for_no_settings():
    assert psb.format_settings_yaml({}) == ""


@allure.feature("pysweep")
def test_format_settings_yaml_stringifies_what_yaml_cannot_represent():
    block = psb.format_settings_yaml({"client.question_file": Path("/tmp/q.csv")})
    assert block == "client:\n    question_file: /tmp/q.csv"


@allure.feature("pysweep")
def test_load_parameters_are_logged_as_yaml(caplog, tmp_path):
    cfg = load_config(_client(concurrency=16))

    with caplog.at_level(logging.INFO, logger=psb.logger.name):
        psb.run_client_combination(
            FakeBenchmark(), [], (), cfg.client_combinations()[0], "Run 1.1",
            results_dir=tmp_path, tokenizer="served/model",
        )

    message = next(
        record.getMessage() for record in caplog.records
        if "load parameters" in record.getMessage()
    )
    assert "\nclient:\n" in message
    assert "    question_file: ../questions-short.csv" in message
    assert "    concurrency: 16" in message
    assert "{" not in message and "'" not in message


@allure.feature("pysweep")
def test_load_parameters_line_names_the_derived_tokenizer():
    """Named in the prose, not the YAML block: ``client.tokenizer`` is a ConfigError."""
    cfg = load_config(_client())
    block = psb.format_settings_yaml(
        BenchmarkClientArgs.from_settings(cfg.client_combinations()[0]).snapshot()
    )
    assert "tokenizer" not in block


@allure.feature("pysweep")
def test_run_benchmark_gives_the_caller_its_signal_handlers_back(monkeypatch):
    def fake_run(args, output_file):
        signal.signal(signal.SIGINT, lambda s, f: None)
        signal.signal(signal.SIGTERM, lambda s, f: None)
        return 0, output_file

    before = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    monkeypatch.setattr(psb.benchmark, "_run", fake_run)
    assert psb.benchmark.run_benchmark(object(), output_file="out.csv") == (0, "out.csv")
    assert {sig: signal.getsignal(sig) for sig in before} == before


class _FlakyHelper:
    """Keycloak helper whose first ``failures`` token reads time out."""

    def __init__(self, failures):
        self.failures = failures
        self.reads = 0

    @property
    def access_token(self):
        self.reads += 1
        if self.reads <= self.failures:
            import requests

            raise requests.exceptions.ReadTimeout("Read timed out. (read timeout=10)")
        return f"token-{self.reads}"


@allure.feature("pysweep")
def test_a_timed_out_token_mint_is_retried(tmp_path):
    helper, sleeps = _FlakyHelper(failures=2), []
    psb.write_bearer_file(str(tmp_path / "uat"), helper, workers=2, sleep=sleeps.append)
    assert (tmp_path / "uat").read_text() == "token-3\ntoken-4\n"
    assert sleeps == [psb.TOKEN_RETRY_S] * 2


@allure.feature("pysweep")
def test_token_minting_gives_up_after_the_last_attempt(tmp_path):
    import requests

    helper = _FlakyHelper(failures=psb.TOKEN_ATTEMPTS)
    with pytest.raises(requests.exceptions.ReadTimeout):
        psb.write_bearer_file(str(tmp_path / "uat"), helper, workers=1, sleep=lambda s: None)
    assert helper.reads == psb.TOKEN_ATTEMPTS
