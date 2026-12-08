#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Guard deployed_vector_store, which names the store a vector_databases release runs.

app_pre_install stops a run whose configured store differs from that name, so a
wrong name either replaces a store holding the documents or blocks a valid run.
The values are the user-supplied values app_vector_databases renders into the
release (templates/values.yaml.j2), in the shapes 3.0.1 and 3.1 write.
"""

import importlib.util
from pathlib import Path

import pytest

_PLUGIN = (
    Path(__file__).resolve().parents[4]
    / "deployment" / "roles" / "app_pre_install" / "filter_plugins" / "vector_store.py"
)
_spec = importlib.util.spec_from_file_location("vector_store", _PLUGIN)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
deployed_vector_store = _mod.deployed_vector_store


@pytest.mark.parametrize(
    "values, expected",
    [
        ({"vectorStore": "milvus", "milvus": {"enabled": True}}, "milvus"),
        ({"vectorStore": "redis-cluster", "redis-cluster": {"cluster": {"nodes": 3}}}, "redis-cluster"),
        ({"pgvector": {"enabled": True}, "vector_database_name": "vdb"}, "pgvector"),
        ({"mssql": {"enabled": True, "config": {"mssql_pid": "Express"}}}, "mssql"),
        ({"mssql": {"enabled": "true"}}, "mssql"),
        ({"pgvector": {"enabled": False}, "monitoring": {"enabled": True}}, ""),
        ({}, ""),
        (None, ""),
    ],
)
def test_names_the_deployed_store(values, expected):
    assert deployed_vector_store(values) == expected


def test_registered_as_filter():
    assert _mod.FilterModule().filters()["deployed_vector_store"] is deployed_vector_store
