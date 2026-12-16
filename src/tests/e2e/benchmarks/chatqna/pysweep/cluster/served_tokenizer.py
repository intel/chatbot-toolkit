# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import hashlib
import io
import logging
import shlex
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..provenance.hardware import MODEL_SERVER_CONTAINER, HardwareError, model_server_pods

logger = logging.getLogger(__name__)

# KServe mounts the LLMInferenceService's pvc:// model here.
MODEL_VOLUME = "kserve-pvc-source"
TOKENIZER_FILES = (
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "added_tokens.json",
    "tokenizer.model",
    "vocab.json",
    "merges.txt",
    "chat_template.jinja",
)
REQUIRED_FILES = {"tokenizer_config.json"}


class TokenizerError(Exception):
    """Raised when the served model's tokenizer cannot be copied from its model server."""


@dataclass(frozen=True)
class ServedTokenizer:
    path: Path
    model: str
    sha256: str

    @property
    def label(self) -> str:
        """How runs record the tokenizer: the served model and a digest of its tokenizer files."""
        return f"{self.model}@sha256:{self.sha256[:12]}"


def model_dir(pod) -> str:
    for container in pod.spec.get("containers", []):
        if container.get("name") != MODEL_SERVER_CONTAINER:
            continue
        for mount in container.get("volumeMounts", []):
            if mount.get("name") == MODEL_VOLUME:
                return mount["mountPath"]
    raise TokenizerError(f"Pod {pod.name} has no '{MODEL_VOLUME}' volume in container '{MODEL_SERVER_CONTAINER}'.")


def tar_command(directory: str) -> list[str]:
    names = " ".join(TOKENIZER_FILES)
    return ["sh", "-c", f"cd {shlex.quote(directory)} && set -- && for f in {names}; do "
            "[ -f \"$f\" ] && set -- \"$@\" \"$f\"; done; tar cf - \"$@\""]


def extract(data: bytes, dest: Path) -> dict[str, bytes]:
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive.getmembers():
            if member.isfile() and member.name in TOKENIZER_FILES:
                files[member.name] = archive.extractfile(member).read()
    for name, content in files.items():
        (dest / name).write_bytes(content)
    return files


def digest(files: dict[str, bytes]) -> str:
    sha = hashlib.sha256()
    for name in sorted(files):
        sha.update(name.encode() + b"\0" + hashlib.sha256(files[name]).digest())
    return sha.hexdigest()


def fetch_tokenizer(model: str, workdir: str | Path) -> ServedTokenizer:
    """Copy the tokenizer files the model server of ``model`` loaded into a new directory under ``workdir``."""
    try:
        pod = model_server_pods(model)[0]
    except HardwareError as exc:
        raise TokenizerError(str(exc)) from exc
    directory = model_dir(pod)
    try:
        result = pod.exec(tar_command(directory), container=MODEL_SERVER_CONTAINER)
    except Exception as exc:  # noqa: BLE001
        raise TokenizerError(f"Cannot copy the tokenizer out of {pod.name}:{directory} ({exc}).") from exc
    data = result.stdout if isinstance(result.stdout, bytes) else result.stdout.encode("latin-1")
    dest = Path(tempfile.mkdtemp(prefix=f"{model}-", dir=workdir))
    try:
        files = extract(data, dest)
    except tarfile.TarError as exc:
        raise TokenizerError(f"The tokenizer copied from {pod.name}:{directory} is not a tar archive ({exc}).") from exc
    missing = REQUIRED_FILES - files.keys()
    if missing:
        raise TokenizerError(f"{pod.name}:{directory} has no {', '.join(sorted(missing))}; found {sorted(files)}.")
    tokenizer = ServedTokenizer(dest, model, digest(files))
    logger.info("Copied the tokenizer of %s from %s:%s (%s).", model, pod.name, directory, ", ".join(sorted(files)))
    return tokenizer
