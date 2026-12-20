#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Guard app_pre_install/tasks/vector_store_guard.yaml, which stops a run whose
configured vector store differs from the deployed one.

The task file runs on localhost with its Helm lookup replaced by the fixture
release; the comparison and the stop are the real tasks, so is the role's filter.
No cluster is used; the test is skipped when Ansible is not installed.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytest.importorskip("ansible")

_ROLES_DIR = Path(__file__).resolve().parents[4] / "deployment" / "roles"
_ROLE = _ROLES_DIR / "app_pre_install"

_PLAY = """
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: app_pre_install
        tasks_from: vector_store_guard.yaml
"""


def _roles(tmp_path):
    """app_pre_install with the guard's Helm lookup replaced by the fixture release."""
    tasks = yaml.safe_load((_ROLE / "tasks" / "vector_store_guard.yaml").read_text())
    lookup = [t for t in tasks if "kubernetes.core.helm_info" in t]
    assert len(lookup) == 1
    stub = {"name": lookup[0]["name"], "ansible.builtin.set_fact": {lookup[0]["register"]: "{{ fixture_release }}"}}
    if "when" in lookup[0]:
        stub["when"] = lookup[0]["when"]
    role = tmp_path / "roles" / "app_pre_install"
    (role / "tasks").mkdir(parents=True)
    for sub in ("defaults", "filter_plugins"):
        (role / sub).symlink_to(_ROLE / sub)
    (role / "tasks" / "vector_store_guard.yaml").write_text(
        yaml.safe_dump([stub if t is lookup[0] else t for t in tasks], sort_keys=False))
    return str(tmp_path / "roles")


def _run(tmp_path, deployed_values, configured, enabled=True):
    (tmp_path / "play.yaml").write_text(_PLAY)
    release = {} if deployed_values is None else {"status": {"values": deployed_values}}
    extra = {"env_dir": str(tmp_path / "prod"), "fixture_release": release,
             "vector_databases_enabled": enabled}
    if configured is not None:
        extra["vector_databases_vector_store"] = configured
    (tmp_path / "vars.json").write_text(json.dumps(extra))
    return subprocess.run(
        [sys.executable, "-m", "ansible", "playbook", "-i", "localhost,", "-c", "local",
         "-e", f"@{tmp_path / 'vars.json'}", str(tmp_path / "play.yaml")],
        env={"ANSIBLE_ROLES_PATH": _roles(tmp_path), "ANSIBLE_NOCOLOR": "1",
             "PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        capture_output=True, text=True, check=False,
    )


_REDIS = {"vectorStore": "redis-cluster"}
_MILVUS = {"vectorStore": "milvus", "milvus": {"enabled": True}}


def test_a_store_change_stops_the_run(tmp_path):
    proc = _run(tmp_path, _REDIS, "milvus")
    assert proc.returncode != 0
    assert "would change from 'redis-cluster' to 'milvus'" in proc.stdout
    assert 'vector_databases_vector_store: \\"redis-cluster\\"' in proc.stdout
    assert "--env prod" in proc.stdout


def test_the_default_store_is_compared_when_the_key_is_unset(tmp_path):
    proc = _run(tmp_path, _REDIS, None)
    assert proc.returncode != 0
    assert "would change from 'redis-cluster' to 'milvus'" in proc.stdout


def test_a_store_change_to_pgvector_names_it(tmp_path):
    proc = _run(tmp_path, {"pgvector": {"enabled": True}}, "milvus")
    assert proc.returncode != 0
    assert "would change from 'pgvector' to 'milvus'" in proc.stdout


@pytest.mark.parametrize(
    "deployed, configured, enabled",
    [
        (_MILVUS, "milvus", True),        # same store
        (_REDIS, "redis-cluster", True),  # same store, pinned
        (None, "milvus", True),           # nothing deployed
        (_REDIS, "milvus", False),        # vector store not part of this install
        (_REDIS, "", True),               # no store configured
    ],
)
def test_continues_when_the_store_is_unchanged_or_not_in_use(tmp_path, deployed, configured, enabled):
    proc = _run(tmp_path, deployed, configured, enabled=enabled)
    assert proc.returncode == 0, proc.stdout
