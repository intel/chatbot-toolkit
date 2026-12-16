# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import io
import subprocess
import tarfile
from types import SimpleNamespace

import allure
import pytest

from tests.e2e.benchmarks.chatqna.pysweep.cluster import served_tokenizer as st
from tests.e2e.benchmarks.chatqna.pysweep.provenance.hardware import HardwareError

FILES = {"tokenizer.json": b'{"model": {}}', "tokenizer_config.json": b"{}", "special_tokens_map.json": b"{}"}


def _tar(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


class _Pod:
    name = "llama3-8b-awq-kserve-0"

    def __init__(self, stdout=b"", mount="/mnt/models", error=None):
        self.spec = {"containers": [{"name": "main", "volumeMounts": [{"name": st.MODEL_VOLUME, "mountPath": mount}]}]}
        self.stdout, self.error, self.commands = stdout, error, []

    def exec(self, command, container=None):
        self.commands.append((command, container))
        if self.error:
            raise self.error
        return SimpleNamespace(stdout=self.stdout)


@pytest.fixture
def pod(monkeypatch):
    holder = SimpleNamespace(pod=_Pod(_tar(FILES)))
    monkeypatch.setattr(st, "model_server_pods", lambda model: [holder.pod])
    return holder


@allure.feature("pysweep")
def test_the_tokenizer_files_are_copied_and_labelled_by_model_and_digest(pod, tmp_path):
    tokenizer = st.fetch_tokenizer("llama3-8b-awq", tmp_path)
    assert {p.name: p.read_bytes() for p in tokenizer.path.iterdir()} == FILES
    assert tokenizer.path.parent == tmp_path
    assert tokenizer.label == f"llama3-8b-awq@sha256:{st.digest(FILES)[:12]}"
    assert pod.pod.commands[0][1] == "main"


@allure.feature("pysweep")
def test_the_digest_depends_on_the_files_not_their_order():
    assert st.digest(FILES) == st.digest(dict(reversed(FILES.items())))
    assert st.digest(FILES) != st.digest({**FILES, "tokenizer.json": b"{}"})


@allure.feature("pysweep")
def test_only_tokenizer_files_are_extracted(pod, tmp_path):
    pod.pod.stdout = _tar({**FILES, "../escape.json": b"x", "model.safetensors": b"weights"})
    tokenizer = st.fetch_tokenizer("llama3-8b-awq", tmp_path)
    assert sorted(p.name for p in tokenizer.path.iterdir()) == sorted(FILES)
    assert not (tmp_path / "escape.json").exists()


@allure.feature("pysweep")
def test_a_model_without_tokenizer_config_is_an_error(pod, tmp_path):
    pod.pod.stdout = _tar({"tokenizer.json": b"{}"})
    with pytest.raises(st.TokenizerError, match="tokenizer_config.json"):
        st.fetch_tokenizer("llama3-8b-awq", tmp_path)


@allure.feature("pysweep")
def test_an_exec_failure_names_the_pod(pod, tmp_path):
    pod.pod.error = RuntimeError("forbidden")
    with pytest.raises(st.TokenizerError, match="llama3-8b-awq-kserve-0:/mnt/models.*forbidden"):
        st.fetch_tokenizer("llama3-8b-awq", tmp_path)


@allure.feature("pysweep")
def test_no_running_model_server_is_an_error(monkeypatch, tmp_path):
    def none(model):
        raise HardwareError(f"No running model-server pod of {model!r}")

    monkeypatch.setattr(st, "model_server_pods", none)
    with pytest.raises(st.TokenizerError, match="No running model-server pod"):
        st.fetch_tokenizer("llama3-8b-awq", tmp_path)


@allure.feature("pysweep")
def test_the_model_directory_is_the_kserve_model_mount():
    assert st.model_dir(_Pod(mount="/models/llama")) == "/models/llama"
    with pytest.raises(st.TokenizerError, match=st.MODEL_VOLUME):
        st.model_dir(SimpleNamespace(name="p", spec={"containers": [{"name": "main", "volumeMounts": []}]}))


@allure.feature("pysweep")
def test_the_tar_command_archives_only_the_present_tokenizer_files(tmp_path):
    for name, content in FILES.items():
        (tmp_path / name).write_bytes(content)
    (tmp_path / "model.safetensors").write_bytes(b"weights")
    archive = subprocess.run(st.tar_command(str(tmp_path)), capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        assert sorted(tar.getnames()) == sorted(FILES)
