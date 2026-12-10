# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging
import os
from pathlib import Path

import yaml

from ..provenance.paths import REPO_ROOT, deploy_roots, is_file

logger = logging.getLogger(__name__)

# MM_CONFIG is what the ai-solutions ./model-manager wrapper exports.
CATALOG_ENV_VARS = ("PYSWEEP_MODEL_CATALOG", "MM_CONFIG")
DEPLOY_CATALOG_ENV_VAR = "PYSWEEP_MODEL_CATALOG"
# The copy app_inference_models seeds from deployment/models.yaml and deploys from.
DEPLOY_CATALOG_NAME = "models-rag.yaml"
LLM_CATEGORY = "llm"

CATALOG_FALLBACKS = (
    *(
        str(root / "env" / "local" / name)
        for root in deploy_roots()
        for name in ("models-rag.yaml", "models.yaml")
    ),
    str(REPO_ROOT / "deployment" / "models.yaml"),
)


class CatalogError(Exception):
    """Raised when the model catalog is missing, malformed, or lacks a model."""


def catalog_path() -> Path:
    for var in CATALOG_ENV_VARS:
        configured = os.getenv(var)
        if configured:
            path = Path(configured)
            if not is_file(path):
                raise CatalogError(
                    f"{var}={configured!r} does not point at a readable file."
                )
            return path

    for candidate in CATALOG_FALLBACKS:
        path = Path(candidate)
        if is_file(path):
            return path

    raise CatalogError(
        "Cannot find a model-manager catalog. Set PYSWEEP_MODEL_CATALOG (or "
        "MM_CONFIG) to the models.yaml the deployment was built from; tried "
        f"{list(CATALOG_FALLBACKS)}."
    )


def deploy_catalog_path() -> Path:
    """The catalog the deployment's models come from: the env's ``models-rag.yaml``."""
    configured = os.getenv(DEPLOY_CATALOG_ENV_VAR)
    if configured:
        path = Path(configured)
        if not is_file(path):
            raise CatalogError(f"{DEPLOY_CATALOG_ENV_VAR}={configured!r} does not point at a readable file.")
        return path
    candidates = [root / "env" / "local" / DEPLOY_CATALOG_NAME for root in deploy_roots()]
    for path in candidates:
        if is_file(path):
            return path
    raise CatalogError(
        f"Cannot find the deployment's model catalog; tried {[str(p) for p in candidates]}. "
        f"Set {DEPLOY_CATALOG_ENV_VAR} to the {DEPLOY_CATALOG_NAME} the deployment was installed with."
    )


def _read_catalog(resolved: Path) -> dict:
    try:
        raw = yaml.safe_load(resolved.read_text())
    except OSError as exc:
        raise CatalogError(f"Cannot read model catalog '{resolved}': {exc}") from exc
    except yaml.YAMLError as exc:
        raise CatalogError(f"Model catalog '{resolved}' is not valid YAML: {exc}") from exc

    if not isinstance(raw, dict):
        raise CatalogError(
            f"Model catalog '{resolved}' must be a mapping at the top level, "
            f"got {type(raw).__name__}."
        )
    return raw


def load_catalog(path: str | Path | None = None) -> dict[str, dict]:
    """Return ``{name: entry}`` for every model in the catalog."""
    resolved = Path(path) if path is not None else catalog_path()
    raw = _read_catalog(resolved)
    models = raw.get("models") or []
    if not isinstance(models, list):
        raise CatalogError(
            f"Model catalog '{resolved}' has a 'models' key that is not a list."
        )

    catalog: dict[str, dict] = {}
    for entry in models:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if name:
            catalog[str(name)] = entry
    if not catalog:
        raise CatalogError(f"Model catalog '{resolved}' declares no named models.")
    logger.debug("Loaded %d model(s) from catalog %s.", len(catalog), resolved)
    return catalog


def known_models(path: str | Path | None = None) -> list[str]:
    """Sorted catalog names: the valid ``llms.model`` values."""
    return sorted(load_catalog(path))


def model_entry(name: str, path: str | Path | None = None) -> dict:
    """Return one model's catalog entry, or raise listing the available names."""
    catalog = load_catalog(path)
    if name not in catalog:
        raise CatalogError(
            f"Model {name!r} is not in the model-manager catalog. "
            f"Available: {sorted(catalog)}. Note that llms.model takes catalog "
            "*names* (e.g. 'llama3-8b-awq'), not HuggingFace repo ids."
        )
    return catalog[name]


def tokenizer_for(name: str, path: str | Path | None = None) -> str:
    """Return the HF repo id whose tokenizer matches the model deployed as ``name``."""
    entry = model_entry(name, path)
    model_id = entry.get("model_id")
    if not model_id:
        raise CatalogError(
            f"Catalog entry for {name!r} has no 'model_id', so the matching "
            "HuggingFace tokenizer cannot be determined."
        )
    return str(model_id)


def llm_problems(name: str, path: str | Path) -> list[str]:
    """Why ``name`` cannot be swept as the pipeline's LLM from this catalog; empty when it can."""
    raw = _read_catalog(Path(path))
    catalog = load_catalog(path)
    if name not in catalog:
        return [f"{name!r} is not in {path}; allowed LLMs: {sorted(llm_names(path))}."]
    entry = catalog[name]
    problems = []
    category = _category(raw, entry)
    if category != LLM_CATEGORY:
        problems.append(f"{name!r} is a {category or 'category-less'} model in {path}, not an {LLM_CATEGORY}.")
    if not entry.get("model_id"):
        problems.append(f"{name!r} has no model_id in {path}, so its tokenizer is unknown.")
    defaults = raw.get("defaults") or {}
    runtime = entry.get("runtime") or defaults.get("runtime")
    runtimes = raw.get("runtimes") or {}
    if runtime not in runtimes:
        problems.append(f"{name!r} uses runtime {runtime!r}, which {path} does not declare.")
        return problems
    version = entry.get("server_version") or runtimes[runtime].get("default_version")
    image = ((runtimes[runtime].get("versions") or {}).get(str(version)) or {}).get("image")
    if not image:
        problems.append(f"{name!r} needs {runtime} {version}, which has no image under runtimes.{runtime}.versions.")
    return problems


def _category(raw: dict, entry: dict) -> str | None:
    return entry.get("category") or (raw.get("defaults") or {}).get("category")


def llm_names(path: str | Path) -> set[str]:
    """Catalog names of every LLM in the catalog at ``path``."""
    raw = _read_catalog(Path(path))
    return {name for name, entry in load_catalog(path).items() if _category(raw, entry) == LLM_CATEGORY}


def catalog_sizing(name: str, path: str | Path) -> dict:
    """``{cpu, memory, replicas}`` model-manager deploys ``name`` with when given no sizing flags."""
    raw = _read_catalog(Path(path))
    entry = model_entry(name, path)
    defaults = raw.get("defaults") or {}
    runtime = entry.get("runtime") or defaults.get("runtime")
    categories = ((raw.get("runtimes") or {}).get(runtime) or {}).get("categories") or {}
    category_defaults = (categories.get(_category(raw, entry)) or {}).get("defaults") or {}
    cpu = entry.get("cpu", category_defaults.get("cpu"))
    return {
        "cpu": None if cpu is None else str(cpu),
        "memory": entry.get("memory", category_defaults.get("memory")),
        "replicas": int(entry.get("replicas", defaults.get("replicas", 1))),
    }
