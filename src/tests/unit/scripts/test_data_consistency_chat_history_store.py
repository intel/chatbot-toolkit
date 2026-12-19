#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

import pytest

pytest.importorskip("ansible")

_ROLE_DIR = Path(__file__).resolve().parents[4] / "deployment" / "roles" / "app_data_consistency"

_PLAY = """
- hosts: localhost
  gather_facts: false
  vars_files:
    - {defaults}
  tasks:
    - ansible.builtin.include_tasks: {tasks}
    - ansible.builtin.copy:
        content: "{{{{ _dc_ch_store | to_json }}}}"
        dest: "{{{{ out_file }}}}"
        mode: "0644"
"""


def _pick(run_play, statefulsets):
    proc, store = run_play(_PLAY.format(
        defaults=_ROLE_DIR / "defaults" / "main.yaml",
        tasks=_ROLE_DIR / "tasks" / "chat_history_store.yaml"), {"_dc_ch_legacy": {"resources": statefulsets}})
    assert proc.returncode == 0, proc.stdout
    return store, {e["name"]: e for e in store["env"]}


def test_the_3_1_store_is_counted_while_its_statefulset_is_there(run_play):
    store, env = _pick(run_play, [{"metadata": {"name": "chat-history-mongodb-postgresql"}}])
    assert store["workload"] == "chat-history-mongodb-postgresql"
    assert store["method"] == "documentdb collection count"
    assert env["PGPASSWORD"] == {"name": "PGPASSWORD", "secret": "mongo-database-secret", "key": "POSTGRES_PASSWORD"}
    assert "documentdb_api.collection('CHAT_HISTORY', 'chat_history_collection')" in env["COUNT_SQL"]["value"]


def test_the_table_is_counted_once_the_3_1_store_is_gone(run_play):
    store, env = _pick(run_play, [])
    assert store["workload"] == "chat-history-postgresql"
    assert store["method"] == "table row count"
    assert env["PGPASSWORD"] == {"name": "PGPASSWORD", "secret": "chat-history-postgresql-secret", "key": "password"}
    assert env["PGUSER"]["value"] == env["PGDATABASE"]["value"] == "chat_history"
    assert env["COUNT_SQL"]["value"] == "SELECT count(*) FROM chat_histories;"
