#!/bin/python3
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import argparse
import csv
import logging
import re
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

import requests
import yaml

from tests.e2e.benchmarks.chatqna import benchmark
from tests.e2e.benchmarks.chatqna.benchmark import duration_to_seconds
from tests.e2e.benchmarks.chatqna.pysweep.properties.base import (
    Plane,
    Property,
    PropertyApplyError,
    PropertyReadError,
)
from tests.e2e.benchmarks.chatqna.pysweep.client_args import (
    DERIVED_FLAGS,
    QUESTION_FILE,
    TOKENIZER,
    BenchmarkClientArgs,
    conflicting_flags,
    derived_flag_reason,
)
from tests.e2e.benchmarks.chatqna.pysweep.config import (
    ClientCombination,
    Combination,
    PropertySetting,
    SweepConfig,
    load_config,
    load_run_config,
)
from tests.e2e.benchmarks.chatqna.pysweep.cluster import model_catalog
from tests.e2e.benchmarks.chatqna.pysweep.cluster.model_manager import (
    OWNER_LABEL,
    ModelManager,
    ModelManagerError,
    Sizing,
)
from tests.e2e.benchmarks.chatqna.pysweep.cluster.vector_db import edp_client, edp_enabled, observed_settings
from tests.e2e.benchmarks.chatqna.pysweep.pre_bench import NUM_VECTORS, run_pre_bench, seed
from tests.e2e.benchmarks.chatqna.pysweep.provenance import MetadataError, collect_metadata
from tests.e2e.benchmarks.chatqna.pysweep.results import (
    DEFAULT_SUMMARIES_DIR,
    SweepResults,
    prepare_summaries_dir,
    read_requests,
    run_record,
    summarize_requests,
)
from tests.e2e.benchmarks.chatqna.pysweep.cluster.fingerprint import (
    FingerprintClient,
    default_transport,
)
from tests.e2e.benchmarks.chatqna.pysweep.cluster.served_model import ServedModel
from tests.e2e.benchmarks.chatqna.pysweep.cluster.served_tokenizer import (
    ServedTokenizer,
    TokenizerError,
    fetch_tokenizer,
)
from tests.e2e.benchmarks.chatqna.pysweep.properties.llm_model import LlmModel

LLM_MODEL = "llms.model"
# GMC appends this ConfigMap's model name after the step config, so it would win over llms.model.
LEGACY_VLLM_CONFIGMAP = "vllm-config"
# What the prompt-template microservice sends every request.
PIPELINE_MESSAGES = [{"role": "system", "content": "context"}, {"role": "user", "content": "question"}]

logger = logging.getLogger(__name__)

CHATQNA_PATH = "/api/v1/chatqna"

# Relative sweep-config paths resolve against this directory, not the CWD.
PYSWEEP_DIR = Path(__file__).resolve().parent


class SweepError(Exception):
    """Raised when a combination cannot be applied or fails verification."""


PREFLIGHT_FAILED = 2


class PreflightError(SweepError):
    """Raised before anything is applied when a sweep precondition is not met."""


def build_property(setting: PropertySetting, fingerprint_client: FingerprintClient) -> Property:
    """Instantiate the Property for a config leaf, dispatching on its plane."""
    if setting.property_cls.plane == Plane.RUNTIME_API:
        return setting.property_cls(fingerprint_client)
    if setting.property_cls.plane == Plane.K8S_SPEC:
        return setting.property_cls()
    raise SweepError(
        f"No builder for property '{setting.property_cls.__name__}' "
        f"(plane {setting.property_cls.plane.value}); wire it up in build_property()."
    )


def apply_combination(
    combination: Combination, fingerprint_client: FingerprintClient
) -> dict:
    """Apply, converge and verify one combination; return the observed snapshot."""
    properties = [(setting, build_property(setting, fingerprint_client)) for setting in combination]

    for setting, prop in properties:
        logger.info("Applying %s = %r", setting.path, setting.value)
        try:
            prop.apply(setting.value)
        except (PropertyApplyError, NotImplementedError) as exc:
            raise SweepError(f"{setting.path}: {exc}") from exc

    for setting, prop in properties:
        try:
            prop.wait_until_ready(setting.value)
        except PropertyApplyError as exc:
            raise SweepError(f"{setting.path}: {exc}") from exc

    snapshot = {}
    for setting, prop in properties:
        observed = prop.read()
        if not prop.is_satisfied(setting.value):
            raise SweepError(
                f"{setting.path}: desired {setting.value!r} not satisfied; "
                f"observed {observed!r} after apply/converge."
            )
        snapshot[setting.path] = observed
    return snapshot


@dataclass
class RestoreOutcome:
    ok: bool = True


@contextmanager
def runtime_settings_restored(config: SweepConfig, fingerprint_client: FingerprintClient):
    """Yield a RestoreOutcome; put every runtime-API knob the sweep sets back to its value before the sweep."""
    outcome = RestoreOutcome()
    originals = []
    for path, property_cls, _ in config.iter_settings():
        if property_cls.plane != Plane.RUNTIME_API:
            continue
        prop = property_cls(fingerprint_client)
        try:
            originals.append((path, prop, prop.read()))
        except PropertyReadError as exc:
            raise SweepError(f"{path}: cannot record the value to restore after the sweep: {exc}") from exc
    if originals:
        logger.info("Restoring after the sweep: %s.", ", ".join(f"{path}={value!r}" for path, _, value in originals))
    try:
        yield outcome
    finally:
        for path, prop, value in originals:
            try:
                prop.apply(value)
                prop.wait_until_ready(value)
            except Exception as exc:  # noqa: BLE001
                outcome.ok = False
                logger.error("Could not restore %s to %r: %s; set it back by hand.", path, value, exc)
        if originals and outcome.ok:
            logger.info("Restored %s.", ", ".join(f"{path}={value!r}" for path, _, value in originals))


def resolve_tokenizer(workdir: str | Path) -> ServedTokenizer:
    """Copy the tokenizer of the observed served model from its model server into ``workdir``."""
    try:
        served = ServedModel().read()
    except PropertyReadError as exc:
        raise SweepError(
            f"Cannot determine the served model to tokenize with: {exc}. "
            f"The benchmark's -m must be the tokenizer of the model the "
            f"deployment serves."
        ) from exc
    try:
        return fetch_tokenizer(served, workdir)
    except TokenizerError as exc:
        raise SweepError(f"Cannot load the tokenizer of the served model '{served}': {exc}") from exc


def _slug(value) -> str:
    return re.sub(r"[^0-9A-Za-z_]+", "-", str(value)).strip("-")


def _settings_slug(settings, only=None) -> str:
    return "_".join(
        f"{_slug(s.path.rsplit('.', 1)[-1])}-{_slug(s.value)}"
        for s in settings
        if only is None or s.path in only
    )


def combination_slug(combination: Combination, only=None) -> str:
    """A short, unique-per-combination tag like ``max_new_tokens-128``."""
    return _settings_slug(combination, only)


def client_combination_slug(client_combination: ClientCombination, only=None) -> str:
    """A short tag for one client combination, e.g. ``concurrency-4_duration-3m``."""
    return _settings_slug(client_combination, only)


def result_file_name(
    combination: Combination,
    client_combination: ClientCombination,
    only=None,
    fallback: str = "single",
) -> str:
    """Result CSV file name for one run; names only the varying knobs to stay under 255 bytes."""
    slug = "_".join(
        part
        for part in (
            combination_slug(combination, only),
            client_combination_slug(client_combination, only),
        )
        if part
    )
    return f"bench_{slug or fallback}.result.csv"


# benchmark.py writes none: Jenkins' perf-e2e parsing reads its files positionally.
CSV_HEADER = "input_tokens,output_tokens,ttft_s,e2e_s,error,status_code\n"


def add_csv_header(output_file) -> None:
    path = Path(output_file)
    if path.exists():
        path.write_text(CSV_HEADER + path.read_text())


def count_result_rows(output_file) -> int:
    """Number of data rows the benchmark wrote (0 if the file is missing)."""
    path = Path(output_file)
    if not path.exists():
        return 0
    with path.open(newline="") as handle:
        return sum(1 for _ in csv.reader(handle))


KUBERNETES_CLIENT_LOGGERS = ("httpx", "httpcore", "kr8s", "websockets")


# kr8s's port-forward task writes to closed sockets on teardown; asyncio logs harmless reset tracebacks.
class _DropPortForwardTeardownNoise(logging.Filter):
    _NOISE = (
        "ConnectionResetError",
        "Connection lost",
        "Connection reset by peer",
        "client_connected_cb",
    )

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        if record.exc_info and record.exc_info[1] is not None:
            text = f"{text} {record.exc_info[1]!r}"
        return not any(marker in text for marker in self._NOISE)


def configure_kubernetes_client_logs(enabled: bool) -> None:
    if enabled:
        return
    for name in KUBERNETES_CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.getLogger("asyncio").addFilter(_DropPortForwardTeardownNoise())


def resolve_question_file(value: str) -> Path:
    """Resolve a client.question_file against PYSWEEP_DIR; absolute paths pass through."""
    path = Path(value)
    return path if path.is_absolute() else (PYSWEEP_DIR / path)


def question_file_verify(config: SweepConfig) -> None:
    """Raise PreflightError unless every declared client.question_file is a readable file."""
    for value in config.declared_question_files():
        path = resolve_question_file(value)
        if not path.is_file():
            raise PreflightError(
                f"client.question_file '{value}' does not resolve to a readable file "
                f"(looked for {path}). Relative paths are resolved against "
                f"{PYSWEEP_DIR}, not the current directory — the corpora live one "
                f"level up beside benchmark.py, so a bare name needs a '../' prefix "
                f"(e.g. '../questions-short.csv')."
            )
        logger.debug("Preflight: question_file '%s' -> %s", value, path)


def deployment_verify() -> None:
    """Raise PreflightError unless the deployment's domain and EDP state can be read from the cluster."""
    from tests.e2e.benchmarks.chatqna.pysweep.cluster.deployment import DeploymentDiscoveryError, deployment_config

    try:
        deployment_config()
    except DeploymentDiscoveryError as exc:
        raise PreflightError(f"deployment: {exc}") from exc


@contextmanager
def helper_logs_silenced():
    """Hide KeycloakHelper's own error log, whose DNS hints mislead for an auth failure."""
    helper_logger = logging.getLogger("tests.e2e.helpers.keycloak_helper")
    previous = helper_logger.disabled
    helper_logger.disabled = True
    try:
        yield
    finally:
        helper_logger.disabled = previous


def keycloak_reason(exc: Exception) -> str:
    """Keycloak's own ``error_description`` (else ``error``) for a failed token request, else the exception."""
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            body = response.json()
        except ValueError:
            body = {}
        reason = body.get("error_description") or body.get("error") if isinstance(body, dict) else None
        if reason:
            return f"HTTP {response.status_code}, {reason!r}"
        return f"HTTP {response.status_code}"
    return f"{type(exc).__name__}: {exc}"


def credentials_verify(benchmark_args: list[str]) -> None:
    """Raise PreflightError unless pysweep can mint a Keycloak user token (skipped when -b is given)."""
    if "-b" in benchmark_args:
        return
    from tests.e2e.benchmarks.chatqna.pysweep.cluster.auth import keycloak_helper
    from tests.e2e.validation.constants import VITE_KEYCLOAK_REALM

    try:
        helper = keycloak_helper()
    except Exception as exc:  # noqa: BLE001
        raise PreflightError(f"Keycloak: cannot set up token minting ({type(exc).__name__}: {exc}).") from exc
    try:
        with helper_logs_silenced():
            helper.access_token
    except requests.exceptions.ConnectionError as exc:
        raise PreflightError(
            f"Keycloak: cannot reach {helper.erag_auth_domain} ({exc}). Check that the domain resolves from this "
            "host (DNS, /etc/hosts, no_proxy), or pass --domain."
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise PreflightError(
            f"Keycloak: cannot get a user token for {helper.chattool_admin_username!r} in realm "
            f"{VITE_KEYCLOAK_REALM}: {keycloak_reason(exc)}. Check that the account exists, that its password "
            "matches the Secret keycloak/chattool-credentials, and that it has no pending required action such as "
            "UPDATE_PASSWORD ('Account is not fully set up'); or pass a bearer file with -b after '--'."
        ) from exc
    logger.info("Preflight: Keycloak issues user tokens for %s.", helper.chattool_admin_username)


def metadata_verify(enabled: bool) -> dict | None:
    """Raise PreflightError unless every piece of the results' metadata can be collected; return it."""
    if not enabled:
        logger.info("Preflight: metadata collection is off; results will carry no commit_info or hardware.")
        return None
    try:
        metadata = collect_metadata()
    except MetadataError as exc:
        raise PreflightError(f"metadata: {exc}") from exc
    from tests.e2e.benchmarks.chatqna.pysweep.cluster.deployment import deployment_config

    metadata["deployment"] = deployment_config().provenance()
    commit, cpu = metadata["commit_info"], metadata["hardware"]["cpu"]
    logger.info(
        "Preflight: results are attributed to %s on %s (%s), measured on %s (%s).",
        commit["sha"][:12], commit["branch"], commit["description"], cpu["model"], cpu["family"],
    )
    return metadata


def pre_bench_verify(config: SweepConfig) -> None:
    """Raise PreflightError unless the inputs of every declared pre_bench step exist."""
    if NUM_VECTORS in config.pre_bench_settings():
        if not edp_enabled():
            raise PreflightError(f"pre_bench.{NUM_VECTORS} needs EDP, which this deployment does not enable.")
        for path in (seed.DOCUMENTS_CSV, seed.WIKIPARSE):
            if not path.is_file():
                raise PreflightError(f"pre_bench.{NUM_VECTORS} needs {path}, which does not exist.")


def declared_models(config: SweepConfig) -> list[str]:
    return next((values for path, _, values in config.iter_settings() if path == LLM_MODEL), [])


def load_tokenizer(model_id: str):
    from transformers import AutoTokenizer

    return AutoTokenizer.from_pretrained(model_id)


def chat_template_problem(tokenizer, override: str | None) -> str | None:
    """Why the template vLLM will use rejects the pipeline's system + user messages; None if it renders."""
    if override and "{" not in override:
        logger.debug("Chat template %s is a file; not rendered in preflight.", override)
        return None
    try:
        tokenizer.apply_chat_template(PIPELINE_MESSAGES, chat_template=override or None, tokenize=False)
    except Exception as exc:  # noqa: BLE001
        return f"its chat template rejects the pipeline's system + user messages ({exc})"
    return None


def legacy_vllm_configmap_exists() -> bool:
    import kr8s

    from tests.e2e.validation.constants import CHATQNA_NAMESPACE

    try:
        kr8s.objects.ConfigMap.get(LEGACY_VLLM_CONFIGMAP, namespace=CHATQNA_NAMESPACE)
    except kr8s.NotFoundError:
        return False
    return True


def llm_model_verify(config: SweepConfig, tokenizer_loader=load_tokenizer, manager_cls=ModelManager,
                     sizer=None) -> None:
    """Raise PreflightError unless every declared llms.model is an LLM model-manager can deploy here."""
    models = declared_models(config)
    if not models:
        return
    from tests.e2e.benchmarks.chatqna.pysweep.cluster import inference

    try:
        catalog = model_catalog.deploy_catalog_path()
    except model_catalog.CatalogError as exc:
        raise PreflightError(f"{LLM_MODEL}: {exc}") from exc
    problems = []
    if inference.accelerator() != "cpu":
        problems.append("the nodes offer GPUs; swapping models is supported on CPU only.")
    cpu_policy = inference.cpu_policy()
    if cpu_policy is None:
        problems.append(
            "no NRI balloons DaemonSet (kube-system/nri-resource-policy-balloons): pysweep sizes models for the "
            "nri-balloons CPU policy; under best-effort app_inference_models also pins vLLM's OpenMP threads per "
            "role, which pysweep does not reproduce."
        )
    if legacy_vllm_configmap_exists():
        problems.append(f"ConfigMap {LEGACY_VLLM_CONFIGMAP} exists in the pipeline namespace and would override the model.")
    manager = manager_cls(catalog, cpu_policy=cpu_policy)
    sizer = LlmModel(manager=manager, catalog=catalog).sizing_for if sizer is None else sizer
    sizings = {}
    for name in models:
        entry_problems = model_catalog.llm_problems(name, catalog)
        problems += entry_problems
        if entry_problems:
            continue
        try:
            sizings[name] = sizer(name)
        except PropertyApplyError as exc:
            problems.append(f"{name!r}: {exc}")
            continue
        try:
            manager.dry_run(name, sizings[name])
        except ModelManagerError as exc:
            problems.append(f"{name!r}: model-manager cannot render it: {exc}")
        model_id = model_catalog.tokenizer_for(name, catalog)
        try:
            tokenizer = tokenizer_loader(model_id)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{name!r}: cannot load the tokenizer of {model_id} (gated, missing, or no HF_TOKEN?): {exc}")
            continue
        template = chat_template_problem(tokenizer, model_catalog.model_entry(name, catalog).get("chat_template"))
        if template:
            problems.append(f"{name!r}: {template}; add a chat_template to its catalog entry.")
    if problems:
        raise PreflightError(f"{LLM_MODEL}:\n  - " + "\n  - ".join(problems))
    logger.info("Preflight: %s %s are LLMs model-manager can deploy from %s, sized by the installer's replica "
                "calculator: %s.", LLM_MODEL, models, catalog,
                "; ".join(f"{name} {' '.join(sizing.argv())}" for name, sizing in sizings.items()))


def preflight_check(config: SweepConfig, metadata: bool = True, benchmark_args: list[str] = ()) -> dict | None:
    """Run every preflight check; return the results' metadata, if collected."""
    question_file_verify(config)
    deployment_verify()
    pre_bench_verify(config)
    credentials_verify(list(benchmark_args))
    llm_model_verify(config)
    return metadata_verify(metadata)


class LlmModelRestore:
    """Remembers the pipeline's LLM before a sweep that swaps it, and puts it back afterwards."""

    def __init__(self, prop: LlmModel):
        self.prop = prop
        self.model = prop.read()
        serving = prop.served.serving(self.model)
        self.sizing = Sizing(cpu=serving["cpu"], memory=serving["memory"], replicas=serving["replicas"])
        self.declared = prop.declared()
        logger.info(
            "The sweep swaps the LLM; %s (%s) is restored afterwards.", self.model, " ".join(self.sizing.argv())
        )

    def restore(self) -> bool:
        try:
            self.prop.serve(self.model, self.sizing)
            self.prop.declare(self.declared)
            self.prop.wait_until_ready(self.model)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "Could not restore the pipeline's LLM: %s. To do it by hand: ./model-manager deploy %s %s --label %s "
                "--wait, then %s LLM_MODEL_NAME in the GMConnector's Llm step.",
                exc, self.model, " ".join(self.sizing.argv()), OWNER_LABEL,
                f"set it to {self.declared!r}" if self.declared else "remove",
            )
            return False
        logger.info("Restored the pipeline's LLM to %s.", self.model)
        return True


@contextmanager
def llm_model_restored(config: SweepConfig, prop_factory=LlmModel):
    """Yield a RestoreOutcome whose ``ok`` turns False if restoring the original LLM fails."""
    holder = RestoreOutcome()
    if not declared_models(config):
        yield holder
        return
    try:
        restore = LlmModelRestore(prop_factory())
    except (PropertyReadError, PropertyApplyError) as exc:
        raise SweepError(f"{LLM_MODEL}: cannot record the model to restore after the sweep: {exc}") from exc
    try:
        yield holder
    finally:
        holder.ok = restore.restore()


def serving_snapshot(snapshot: dict) -> dict:
    """The swept model's serving size and image, as observed llms.serving.* settings."""
    if LLM_MODEL not in snapshot:
        return {}
    try:
        serving = ServedModel().serving(snapshot[LLM_MODEL])
    except PropertyReadError as exc:
        raise SweepError(f"{LLM_MODEL}: {exc}") from exc
    return {f"llms.serving.{key}": value for key, value in serving.items()}


def provisioned_workers(config: SweepConfig, run_config) -> int:
    """Tokens to mint: one per worker of the widest load, the sweep's or the warm-up's."""
    if duration_to_seconds(run_config.warmup_duration) == 0:
        return config.max_concurrency()
    return max(config.max_concurrency(), run_config.warmup_concurrency)


def chatqna_url() -> str:
    """Return the ChatQNA URL on the domain discovered from the cluster (or --domain)."""
    from tests.e2e.benchmarks.chatqna.pysweep.cluster.deployment import deployment_config

    return f"https://{deployment_config().base_domain_name}{CHATQNA_PATH}"


class ProvisionedArgv(list):
    """Benchmark argv with refresh() to re-mint the bearer file, if pysweep owns it."""

    def __init__(self, argv, refresh=None):
        super().__init__(argv)
        self._refresh = refresh

    def refresh(self) -> None:
        if self._refresh is not None:
            self._refresh()


TOKEN_ATTEMPTS = 3
TOKEN_RETRY_S = 10.0


def mint_token(helper, sleep=time.sleep) -> str:
    """One Keycloak user token, retried: a sweep mints thousands and one slow handshake must not end it."""
    for attempt in range(1, TOKEN_ATTEMPTS + 1):
        try:
            return helper.access_token
        except requests.RequestException as exc:
            if attempt == TOKEN_ATTEMPTS:
                raise
            logger.warning(
                "Minting a Keycloak token failed (%s); retrying in %.0fs (attempt %d/%d).",
                exc, TOKEN_RETRY_S, attempt + 1, TOKEN_ATTEMPTS,
            )
            sleep(TOKEN_RETRY_S)


def write_bearer_file(path: str, helper, workers: int, sleep=time.sleep) -> None:
    """Write one distinct token per worker; APISIX rate-limits per Authorization header value."""
    tokens = [mint_token(helper, sleep) for _ in range(workers)]
    Path(path).write_text("".join(token + "\n" for token in tokens))


@contextmanager
def provision_benchmark_target(benchmark_args: list[str], workers: int = 1):
    """Yield the argv with -s and a minted bearer file (one token per worker) added unless supplied."""
    args = list(benchmark_args)
    refresh = None

    with ExitStack() as stack:
        if "-s" not in args:
            url = chatqna_url()
            logger.info("No -s given; using the deployment's ChatQNA endpoint %s", url)
            args += ["-s", url]

        if "-b" not in args:
            tmp = stack.enter_context(
                tempfile.NamedTemporaryFile("w", suffix=".uat", delete=True)
            )
            from tests.e2e.benchmarks.chatqna.pysweep.cluster.auth import (
                client_token_lifespan,
                keycloak_helper,
            )

            helper = keycloak_helper()
            stack.enter_context(client_token_lifespan(helper))

            def refresh():
                logger.info(
                    "Minting %d Keycloak token(s), one per worker.", workers
                )
                write_bearer_file(tmp.name, helper, workers)

            refresh()
            args += ["-b", tmp.name]

        yield ProvisionedArgv(args, refresh)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Run the ChatQNA benchmark across a pysweep sweep config.",
        epilog="Arguments after '--' are passed verbatim to benchmark.py.",
    )
    parser.add_argument(
        "--sweep",
        required=True,
        help="Path to the sweep config YAML (what to vary; see configs/sweep.yaml).",
    )
    parser.add_argument(
        "--config",
        help="Path to the pysweep run config YAML (how to run; see configs/general.yaml).",
    )
    parser.add_argument(
        "--summaries",
        default=DEFAULT_SUMMARIES_DIR,
        help=(
            "Directory a sweep writes into: results.json (the sweep's run records), "
            "benchmark_summary_results.csv (the same records, one dotted-column row "
            "per run) and per_case_results/ (one per-request CSV per run). Created if "
            "missing. WARNING: the previous sweep's outputs there are DELETED before "
            f"this one starts (default: {DEFAULT_SUMMARIES_DIR})."
        ),
    )
    parser.add_argument(
        "--domain",
        help=(
            "The deployment's domain (ChatQnA, Keycloak and EDP live under it). Default: read "
            "from the keycloak.<domain> HTTPRoute; set it when this machine reaches the cluster "
            "under another name."
        ),
    )
    parser.add_argument(
        "--edp",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Whether EDP is deployed. Default: read from the cluster (the edp-backend Deployment).",
    )
    parser.add_argument(
        "benchmark_args",
        nargs=argparse.REMAINDER,
        help=(
            "Extra arguments forwarded to benchmark.py (prefix with '--'). "
            "Load parameters belong in the sweep config's 'client:' section."
        ),
    )
    args = parser.parse_args(argv)
    # argparse.REMAINDER keeps the leading '--'; drop it so it isn't forwarded.
    if args.benchmark_args and args.benchmark_args[0] == "--":
        args.benchmark_args = args.benchmark_args[1:]
    return args


def resolve_benchmark_argv(config: SweepConfig, benchmark_args: list[str]) -> list[str]:
    """Merge the config's client knobs with the `--` args; raise SweepError on duplicated flags."""
    conflicts = conflicting_flags(benchmark_args, config.declared_client_names())
    derived = [flag for flag in conflicts if flag in DERIVED_FLAGS]
    if derived:
        raise SweepError(
            "benchmark flag(s) "
            + ", ".join(f"{flag} ({derived_flag_reason(flag)})" for flag in derived)
            + " cannot be passed after '--': pysweep derives them from the "
            "deployment and there is no config key for them either."
        )
    if conflicts:
        raise SweepError(
            f"benchmark flag(s) {' '.join(conflicts)} passed after '--' are already "
            f"declared in the sweep config's 'client:' section. Remove them from the "
            f"command line (the sweep config is the source of truth for load "
            f"parameters), or remove the client knob to set it per-invocation."
        )
    return config.client_provisioning_argv() + list(benchmark_args)


def resolve_question_file_argv(argv: list[str]) -> list[str]:
    """Rewrite the -f value to an absolute path; benchmark.py opens it relative to the CWD."""
    argv = list(argv)
    if QUESTION_FILE.flag in argv:
        index = argv.index(QUESTION_FILE.flag) + 1
        argv[index] = str(resolve_question_file(argv[index]))
    return argv


LOG_YAML_INDENT = 4


def format_settings_yaml(values: dict, indent: int = LOG_YAML_INDENT) -> str:
    """Render a {dotted_path: value} mapping as sectioned YAML for logging; "" if empty."""
    if not values:
        return ""

    tree: dict = {}
    for path, value in values.items():
        if not isinstance(value, (str, int, float, bool, type(None))):
            value = str(value)
        section, _, leaf = str(path).rpartition(".")
        if section:
            tree.setdefault(section, {})[leaf] = value
        else:
            tree[leaf] = value

    return yaml.safe_dump(
        tree, indent=indent, sort_keys=False, default_flow_style=False
    ).rstrip("\n")


def format_record_yaml(record: dict, indent: int = LOG_YAML_INDENT) -> str:
    return yaml.safe_dump(
        record, indent=indent, sort_keys=False, default_flow_style=False
    ).rstrip("\n")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def needs_warmup(index: int, combination: Combination, previous: Combination | None) -> bool:
    """Warm up before the first combination and whenever llms.model changes."""
    if index == 1 or previous is None:
        return True
    model = lambda c: next((s.value for s in c if s.path == LLM_MODEL), None)
    return model(combination) != model(previous)


def warm_up(benchmark, bench_argv: list[str], client_combination: ClientCombination, run_config, tokenizer: str,
            label: str) -> None:
    """One unrecorded load at high concurrency, so the router has cached the prompt on every replica."""
    duration = run_config.warmup_duration
    if duration_to_seconds(duration) == 0:
        return
    # Test doubles may pass a plain list.
    if isinstance(bench_argv, ProvisionedArgv):
        bench_argv.refresh()
    overrides = {"client.concurrency": run_config.warmup_concurrency, "client.duration": duration}
    settings = tuple(replace(s, value=overrides[s.path]) if s.path in overrides else s for s in client_combination)
    argv = resolve_question_file_argv(bench_argv + BenchmarkClientArgs.from_settings(settings).to_argv())
    argv += [TOKENIZER.flag, tokenizer]
    logger.info("%s: warming up for %s at %d users (not recorded).", label, duration, run_config.warmup_concurrency)
    with tempfile.TemporaryDirectory() as directory:
        error, output_file = benchmark.run_benchmark(
            benchmark.parse_args(argv), output_file=Path(directory) / "warmup.result.csv"
        )
        rows = count_result_rows(output_file)
    if error or not rows:
        logger.warning("%s: the warm-up ended with error=%s after %d request(s); measuring anyway.", label, error, rows)
    else:
        logger.info("%s: warm-up done, %d request(s).", label, rows)


def run_client_combination(
    benchmark,
    bench_argv: list[str],
    combination: Combination,
    client_combination: ClientCombination,
    label: str,
    results_dir,
    varying_paths=None,
    tokenizer: str | None = None,
) -> tuple[int, Path]:
    """Run one load test; return (error, output_file)."""
    client_args = BenchmarkClientArgs.from_settings(client_combination)
    argv = resolve_question_file_argv(bench_argv + client_args.to_argv())
    if tokenizer is not None:
        argv += [TOKENIZER.flag, tokenizer]
    logger.info(
        "%s load parameters (tokenizer: %s):\n%s",
        label, tokenizer, format_settings_yaml(client_args.snapshot()),
    )

    bench_args = benchmark.parse_args(argv)
    output_file = Path(results_dir) / result_file_name(
        combination, client_combination, only=varying_paths
    )
    error, output_file = benchmark.run_benchmark(bench_args, output_file=output_file)

    rows = count_result_rows(output_file)
    add_csv_header(output_file)
    if rows == 0:
        logger.error(
            "%s produced NO result rows in %s "
            "(endpoint unreachable, all requests failed, or duration too short).",
            label, output_file,
        )
        error = error or 1
    logger.info("%s finished (error=%s, rows=%d); results in %s", label, error, rows, output_file)
    return error, output_file


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)

    run_config = load_run_config(args.config) if args.config else load_run_config({})
    configure_kubernetes_client_logs(run_config.display_kubernetes_client_logs)

    config = load_config(args.sweep)
    bench_argv = resolve_benchmark_argv(config, args.benchmark_args)

    from tests.e2e.benchmarks.chatqna.pysweep.cluster import deployment

    deployment.configure(domain=args.domain, edp=args.edp)
    try:
        metadata = preflight_check(config, run_config.metadata, args.benchmark_args)
    except PreflightError as exc:
        logger.error("Preflight failed, nothing was changed: %s", exc)
        return PREFLIGHT_FAILED

    deployment_combinations = config.deployment_combinations()
    client_combinations = config.client_combinations()
    varying_paths = config.varying_paths()
    edp = edp_client() if edp_enabled() else None
    pre_bench = config.pre_bench_settings()
    run_pre_bench(pre_bench, edp)

    layout = prepare_summaries_dir(args.summaries)
    sweep_results = SweepResults(layout, date=utc_now(), metadata=metadata)

    fingerprint_client = FingerprintClient(default_transport())

    total = len(deployment_combinations) * len(client_combinations)
    logger.info(
        "Sweep: %d deployment combination(s) x %d client combination(s) = %d run(s).",
        len(deployment_combinations), len(client_combinations), total,
    )
    overall_error = 0
    with runtime_settings_restored(config, fingerprint_client) as runtime_restore, \
            llm_model_restored(config) as restore, \
            provision_benchmark_target(bench_argv, provisioned_workers(config, run_config)) as provisioned_argv, \
            tempfile.TemporaryDirectory(prefix="pysweep-tokenizers-") as tokenizer_dir:
        previous = None
        for index, combination in enumerate(deployment_combinations, start=1):
            desired = {s.path: s.value for s in combination}
            logger.info(
                "=== Deployment combination %d/%d: %s ===",
                index, len(deployment_combinations), desired or "(unchanged)",
            )

            snapshot = apply_combination(combination, fingerprint_client)
            snapshot.update(serving_snapshot(snapshot))
            logger.info(
                "Observed configuration under test:\n%s", format_settings_yaml(snapshot)
            )

            tokenizer = resolve_tokenizer(tokenizer_dir)
            edp_settings = observed_settings(edp) if edp else {}
            if edp_settings:
                logger.info("Observed EDP state:\n%s", format_settings_yaml(edp_settings))
            logger.info("Counting tokens with the served model's tokenizer: %s", tokenizer.label)

            if needs_warmup(index, combination, previous) and client_combinations:
                warm_up(benchmark, provisioned_argv, client_combinations[0], run_config, str(tokenizer.path),
                        f"Deployment combination {index}")
            previous = combination

            for client_index, client_combination in enumerate(client_combinations, start=1):
                label = (
                    f"Run {index}.{client_index} "
                    f"(deployment {index}/{len(deployment_combinations)}, "
                    f"client {client_index}/{len(client_combinations)})"
                )
                # Test doubles may yield a plain list.
                if isinstance(provisioned_argv, ProvisionedArgv):
                    provisioned_argv.refresh()
                started_at = utc_now()
                error, output_file = run_client_combination(
                    benchmark, provisioned_argv, combination, client_combination, label,
                    results_dir=layout.per_case_dir,
                    varying_paths=varying_paths, tokenizer=str(tokenizer.path),
                )
                finished_at = utc_now()
                overall_error = overall_error or error

                client = {s.path: s.value for s in client_combination}
                record = sweep_results.add_run(
                    run_record(
                        index=f"{index}.{client_index}",
                        started_at=started_at,
                        finished_at=finished_at,
                        exit_code=error,
                        result_file=sweep_results.pointer(output_file),
                        requested={**pre_bench, **desired, **client},
                        observed={**edp_settings, **snapshot, **client, "client.tokenizer": tokenizer.label},
                        results=summarize_requests(
                            read_requests(output_file),
                            duration_to_seconds(str(client["client.duration"])),
                        ),
                    )
                )
                logger.info("%s record:\n%s", label, format_record_yaml(record))

    logger.info(
        "Sweep results (%d run(s)) written to %s", len(sweep_results.runs), sweep_results.write()
    )
    return overall_error or (0 if runtime_restore.ok and restore.ok else 1)


if __name__ == "__main__":
    sys.exit(main())
