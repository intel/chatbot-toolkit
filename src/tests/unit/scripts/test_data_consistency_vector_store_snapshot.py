#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Guard the vector store part of app_data_consistency's snapshot: skip reasons and the counter it picks."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytest.importorskip("ansible")

_ROLE = Path(__file__).resolve().parents[4] / "deployment" / "roles" / "app_data_consistency"

# The count Job and the workload lookup need a cluster: the stubs record which
# counter ran and answer with the fixture count.
_STUB_QUERY_JOB = """
- ansible.builtin.set_fact:
    _dcj_count: "{{ fixture_count }}"
    _stub_script: "{{ dcj_script }}"
"""
_STUB_RESOLVE_WORKLOAD = """
- ansible.builtin.set_fact:
    _dcw_image: redis
    _dcw_service: headless
    _dcw_replicas: 3
"""

# Answers a lookup with the fixture result through register, so a skipped lookup
# registers as skipped, as the real one does.
_STUB_MODULE = """
from ansible.module_utils.basic import AnsibleModule

m = AnsibleModule(argument_spec={"result": {"type": "dict", "default": {}}})
m.exit_json(**m.params["result"])
"""

_PLAY = """
- hosts: localhost
  gather_facts: false
  vars_files:
    - vars.json
  tasks:
    - ansible.builtin.include_role:
        name: app_data_consistency
        tasks_from: snapshot.yaml
    # A second snapshot in the same play, as an upgrade takes before and after.
    - when: second_release is defined
      block:
        - ansible.builtin.set_fact:
            fixture_release: "{{ {'status': {'status': 'deployed'}} if second_release is sameas true else {} }}"
            fixture_release_fails: "{{ second_release == 'fails' }}"
        - ansible.builtin.include_role:
            name: app_data_consistency
            tasks_from: snapshot.yaml
    - ansible.builtin.copy:
        content: "{{ {'vdb': _data_snapshot.vdb, 'script': _stub_script | default(none)} | to_json }}"
        dest: "{{ out_file }}"
        mode: "0644"
"""


def _vector_store_tasks():
    """The snapshot's tasks up to the vector store's, with the cluster lookups replaced by fixtures."""
    tasks = yaml.safe_load((_ROLE / "tasks" / "snapshot.yaml").read_text())
    kept = [t for t in tasks if "initialize" in t["name"] or "vector store" in t["name"]]
    for t in kept + [b for t in kept for b in t.get("block", [])]:
        if "kubernetes.core.k8s_info" in t:
            del t["kubernetes.core.k8s_info"]
            t["lookup_stub"] = {"result": {"resources": "{{ fixture_namespace }}"}}
        elif "kubernetes.core.helm_info" in t:
            del t["kubernetes.core.helm_info"]
            t["lookup_stub"] = {"result": "{{ fixture_release }}"}
            t["failed_when"] = "fixture_release_fails | bool"
    return kept


def _run(tmp_path, store="milvus", namespace=True, release=True, enabled=True, check=True, count=7,
         second_release=None):
    role = tmp_path / "roles" / "app_data_consistency"
    (role / "tasks").mkdir(parents=True)
    (role / "defaults").symlink_to(_ROLE / "defaults")
    (role / "library").mkdir()
    (role / "library" / "lookup_stub.py").write_text(_STUB_MODULE)
    (role / "tasks" / "snapshot.yaml").write_text(yaml.safe_dump(_vector_store_tasks(), sort_keys=False))
    (role / "tasks" / "query_job.yaml").write_text(_STUB_QUERY_JOB)
    (role / "tasks" / "resolve_workload.yaml").write_text(_STUB_RESOLVE_WORKLOAD)
    (tmp_path / "play.yaml").write_text(_PLAY)
    extra = {
        "out_file": str(tmp_path / "out.json"),
        "registry": "localhost:5000", "tag": "test",
        "fixture_namespace": [{"metadata": {"name": "vdb"}}] if namespace else [],
        "fixture_release": {"status": {"status": "deployed"}} if release is True else {},
        "fixture_count": count,
        "fixture_release_fails": release == "fails",
        "vector_databases_enabled": enabled,
        "data_consistency_check_vdb": check,
        "vector_databases_vector_store": store,
    }
    if second_release is not None:
        extra["second_release"] = second_release
    (tmp_path / "vars.json").write_text(json.dumps(extra))
    proc = subprocess.run(
        [sys.executable, "-m", "ansible", "playbook", "-i", "localhost,", "-c", "local",
         str(tmp_path / "play.yaml")],
        env={"ANSIBLE_ROLES_PATH": str(tmp_path / "roles"), "ANSIBLE_NOCOLOR": "1",
             "PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stdout
    return json.loads((tmp_path / "out.json").read_text())


@pytest.mark.parametrize(
    "store, script, method",
    [
        ("milvus", "query_milvus.sh", "milvus count(*)"),
        ("redis-cluster", "query_vector_store.sh", "redis DBSIZE"),
    ],
)
def test_each_store_is_counted_by_its_own_counter(tmp_path, store, script, method):
    out = _run(tmp_path, store=store)
    assert out["script"] == script
    assert out["vdb"]["status"] == "ok" and out["vdb"]["count"] == 7
    assert out["vdb"]["method"].startswith(method)


@pytest.mark.parametrize("namespace, release", [(False, False), (True, False)])
def test_no_vector_store_deployed_is_a_skip(tmp_path, namespace, release):
    out = _run(tmp_path, namespace=namespace, release=release)
    assert out["script"] is None
    assert out["vdb"]["status"] == "skipped"
    assert out["vdb"]["reason"] == "no vector store deployed (release vdb in namespace vdb)"


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"enabled": False}, "vector_databases_enabled is false"),
        ({"check": False}, "data_consistency_check_vdb is false"),
        ({"store": "mssql"}, "no counter for vector store mssql"),
    ],
)
def test_a_store_turned_off_or_without_counter_names_why(tmp_path, kwargs, reason):
    out = _run(tmp_path, release=True, **kwargs)
    assert out["script"] is None
    assert out["vdb"]["status"] == "skipped"
    assert out["vdb"]["reason"] == reason


def test_a_failed_release_lookup_leaves_the_decision_to_the_count(tmp_path):
    out = _run(tmp_path, release="fails")
    assert out["script"] == "query_milvus.sh"
    assert out["vdb"]["status"] == "ok"


def test_a_failed_lookup_does_not_carry_over_to_the_next_snapshot(tmp_path):
    out = _run(tmp_path, release="fails", second_release=False)
    assert out["vdb"]["status"] == "skipped"
    assert out["vdb"]["reason"] == "no vector store deployed (release vdb in namespace vdb)"
