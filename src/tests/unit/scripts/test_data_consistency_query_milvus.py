#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Guard query_milvus.sh, the Milvus entity count, against a stub curl answering from fixtures."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[4]
    / "deployment" / "roles" / "app_data_consistency" / "files" / "query_milvus.sh"
)

_STUB_CURL = """#!/bin/bash
printf '%s\\n' "$*" >> "$STUB_DIR/argv"
url=""; body=""
while [ $# -gt 0 ]; do
  case "$1" in
    --data-binary) body="$2"; shift 2 ;;
    http*) url="$1"; shift ;;
    *) shift ;;
  esac
done
case "$url" in
  */collections/list) cat "$STUB_DIR/list.json" ;;
  */entities/query)
    c=$(printf '%s' "$body" | jq -r '.collectionName')
    cat "$STUB_DIR/query-$c.json" ;;
  *) echo "unexpected url $url" >&2; exit 2 ;;
esac
"""

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None, reason="needs bash and jq"
)


def _run(tmp_path, collections, counts):
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    curl = stub_bin / "curl"
    curl.write_text(_STUB_CURL)
    curl.chmod(0o755)
    (tmp_path / "list.json").write_text(json.dumps(collections))
    for name, answer in counts.items():
        (tmp_path / f"query-{name}.json").write_text(json.dumps(answer))
    env = {
        "PATH": f"{stub_bin}:/usr/bin:/bin",
        "STUB_DIR": str(tmp_path),
        "MILVUS_URL": "http://milvus.vdb.svc:19530",
        "MILVUS_USERNAME": "root",
        "MILVUS_PASSWORD": "s3cret-value",
        "MILVUS_DB": "vdb",
    }
    return subprocess.run(["bash", str(_SCRIPT)], env=env, capture_output=True, text=True)


def _ok_count(n):
    return {"code": 0, "cost": 0, "data": [{"count(*)": n}]}


def test_sums_count_over_every_collection(tmp_path):
    result = _run(
        tmp_path,
        {"code": 0, "data": ["vdb_nomic_embed_768", "vdb_bge_base_en_768"]},
        {"vdb_nomic_embed_768": _ok_count(3), "vdb_bge_base_en_768": _ok_count(4)},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "DATA_COUNT=7"


def test_empty_database_counts_zero(tmp_path):
    result = _run(tmp_path, {"code": 0, "data": []}, {})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "DATA_COUNT=0"


def test_error_answer_fails_without_a_count(tmp_path):
    result = _run(
        tmp_path,
        {"code": 0, "data": ["vdb_nomic_embed_768"]},
        {"vdb_nomic_embed_768": {"code": 101, "message": "collection not loaded"}},
    )
    assert result.returncode != 0
    assert "DATA_COUNT" not in result.stdout
    assert "collection not loaded" in result.stderr


def test_list_error_fails_without_a_count(tmp_path):
    result = _run(tmp_path, {"code": 1800, "message": "user hasn't authenticated"}, {})
    assert result.returncode != 0
    assert "DATA_COUNT" not in result.stdout


def test_list_without_data_array_fails(tmp_path):
    result = _run(tmp_path, {"code": 0, "data": None}, {})
    assert result.returncode != 0
    assert "DATA_COUNT" not in result.stdout


def test_non_numeric_count_fails(tmp_path):
    result = _run(
        tmp_path,
        {"code": 0, "data": ["vdb_nomic_embed_768"]},
        {"vdb_nomic_embed_768": {"code": 0, "data": []}},
    )
    assert result.returncode != 0
    assert "DATA_COUNT" not in result.stdout


def test_credentials_never_on_curl_command_line(tmp_path):
    result = _run(
        tmp_path,
        {"code": 0, "data": ["vdb_nomic_embed_768"]},
        {"vdb_nomic_embed_768": _ok_count(1)},
    )
    assert result.returncode == 0, result.stderr
    assert "s3cret-value" not in (tmp_path / "argv").read_text()
