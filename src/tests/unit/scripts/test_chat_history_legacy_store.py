#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

import pytest

pytest.importorskip("ansible")

_ROLE_DIR = Path(__file__).resolve().parents[4] / "deployment" / "roles" / "app_chat_history"
_MARK = "chat-history/moved-to-postgresql"

_PLAY = """
- hosts: localhost
  gather_facts: false
  vars_files:
    - {defaults}
    - {vars}
  tasks:
    - block:
        - ansible.builtin.include_tasks: {tasks}
      always:
        - ansible.builtin.copy:
            content: >-
              {{{{ {out} | to_json }}}}
            dest: "{{{{ out_file }}}}"
            mode: "0644"
"""
def _play(run_play, tmp_path, tasks, out, extra_vars):
    return run_play(_PLAY.format(defaults=_ROLE_DIR / "defaults" / "main.yaml", vars=_ROLE_DIR / "vars" / "main.yaml",
                                 tasks=_ROLE_DIR / "tasks" / tasks, out=out),
                    # helm_version and deployment_dir: referenced by role defaults the task files do not use
                    {"helm_version": "v3", "deployment_dir": str(tmp_path), **extra_vars})


def _found(*objects):
    return {"resources": list(objects)}


def _secret(marked=False):
    return {"metadata": {"name": "mongo-database-secret", "annotations": {_MARK: "true"} if marked else {}}}


def _run(run_play, tmp_path, sts, secret):
    return _play(run_play, tmp_path, "legacy_store_state.yaml",
                 "{'move': _chat_history_legacy_store | default(none),"
                 " 'cleanup': _chat_history_legacy_leftovers | default(none)}",
                 {"_chat_history_legacy_sts": sts, "_chat_history_legacy_secret": secret})


def test_a_3_1_store_is_moved(run_play, tmp_path):
    proc, out = _run(run_play, tmp_path, _found({"metadata": {"name": "sts"}}), _found(_secret()))
    assert proc.returncode == 0, proc.stdout
    assert out == {"move": True, "cleanup": False}


def test_a_fresh_install_or_a_second_upgrade_leaves_everything_alone(run_play, tmp_path):
    proc, out = _run(run_play, tmp_path, _found(), _found())
    assert proc.returncode == 0, proc.stdout
    assert out == {"move": False, "cleanup": False}


def test_a_marked_secret_without_its_statefulset_finishes_the_cleanup(run_play, tmp_path):
    proc, out = _run(run_play, tmp_path, _found(), _found(_secret(marked=True)))
    assert proc.returncode == 0, proc.stdout
    assert out == {"move": False, "cleanup": True}


def test_an_unmarked_secret_without_its_statefulset_stops_and_deletes_nothing(run_play, tmp_path):
    proc, out = _run(run_play, tmp_path, _found(), _found(_secret()))
    assert proc.returncode != 0
    assert "no move was recorded" in proc.stdout
    assert out["cleanup"] is None


def test_a_statefulset_without_its_secret_stops_before_the_move(run_play, tmp_path):
    proc, out = _run(run_play, tmp_path, _found({"metadata": {"name": "sts"}}), _found())
    assert proc.returncode != 0
    assert "does not. That store cannot have started without its" in proc.stdout
    assert out["cleanup"] is None


def test_only_the_claims_of_the_3_1_statefulset_are_picked_for_deletion(run_play, tmp_path):
    names = ["postgresql-data-chat-history-mongodb-postgresql-0", "postgresql-data-chat-history-mongodb-postgresql-1",
             "data-chat-history-postgresql-0", "postgresql-data-chat-history-mongodb-postgresql-backup",
             "postgresql-data-chat-history-mongodb-postgresql-0-copy", "x-postgresql-data-chat-history-mongodb-postgresql-0"]
    proc, out = _play(run_play, tmp_path, "legacy_store_claims.yaml", "_chat_history_legacy_claims",
                      {"_chat_history_pvcs": {"resources": [{"metadata": {"name": n}} for n in names]}})
    assert proc.returncode == 0, proc.stdout
    assert out == names[:2]


def test_the_migration_job_gets_what_the_migration_reads(run_play, tmp_path):
    pod_spec = {"securityContext": {"runAsNonRoot": True}, "nodeSelector": {"pool": "a"},
                "containers": [{"name": "chat-history-svc", "image": "r/chat-history:t"}]}
    render = tmp_path / "render_job.yaml"
    render.write_text(f"""
- ansible.builtin.set_fact:
    _chat_history_job_manifest: "{{{{ lookup('template', '{_ROLE_DIR / "templates" / "migrate-documentdb-job.yaml.j2"}') | from_yaml }}}}"
""")
    proc, job = _play(run_play, tmp_path, render, "_chat_history_job_manifest",
                      {"_chat_history_pod_spec": pod_spec, "_chat_history_container": pod_spec["containers"][0]})
    assert proc.returncode == 0, proc.stdout
    spec = job["spec"]["template"]["spec"]
    assert {k: spec.get(k) for k in ("securityContext", "nodeSelector", "tolerations")} == {
        "securityContext": {"runAsNonRoot": True}, "nodeSelector": {"pool": "a"}, "tolerations": None}
    (container,) = spec["containers"]
    assert container["image"] == "r/chat-history:t"
    env = {e["name"]: e.get("value", e.get("valueFrom", {}).get("secretKeyRef")) for e in container["env"]}
    # What _dsn in src/comps/chat_history/utils/migrate_documentdb.py reads; the 3.1 Secret's keys; the new Secret's key.
    assert env["SOURCE_POSTGRES_HOST"] == "chat-history-mongodb-postgresql"
    assert {env[f"SOURCE_{k}"]["key"] for k in ("POSTGRES_USER", "POSTGRES_PASSWORD", "DATABASE_NAME")} == {
        "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"}
    assert {env[f"SOURCE_{k}"]["name"] for k in ("POSTGRES_USER", "POSTGRES_PASSWORD", "DATABASE_NAME")} == {
        "mongo-database-secret"}
    assert (env["CHAT_HISTORY_POSTGRES_HOST"], env["CHAT_HISTORY_POSTGRES_USER"], env["CHAT_HISTORY_DATABASE_NAME"]) == (
        "chat-history-postgresql", "chat_history", "chat_history")
    assert env["CHAT_HISTORY_POSTGRES_PASSWORD"] == {"name": "chat-history-postgresql-secret", "key": "password"}
