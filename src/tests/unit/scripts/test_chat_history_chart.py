#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Render the chat-history chart with `helm template`: the service and its wait-for-postgresql
init container reach the PostgreSQL the subchart creates, under its Service name and port,
with its database, user and password Secret. Skipped where helm is not installed, except in
CI, where the tox env installs it.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

_CHART = Path(__file__).resolve().parents[4] / "deployment" / "components" / "chat_history"

pytestmark = pytest.mark.skipif(shutil.which("helm") is None and not os.environ.get("CI"),
                                reason="helm is not installed")


@pytest.fixture(scope="module")
def objects():
    # charts/*.tgz is not in git; the dependency is local (file://)
    subprocess.run(["helm", "dependency", "build", "--skip-refresh", str(_CHART)], check=True, capture_output=True)
    out = subprocess.run(["helm", "template", "t", str(_CHART), "-n", "chat-history"],
                         check=True, capture_output=True, text=True).stdout
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(out) if d}


def _env(container):
    return {e["name"]: e.get("value", e.get("valueFrom")) for e in container.get("env", [])}


def test_the_service_reaches_the_subchart_postgresql(objects):
    pod = objects[("Deployment", "chat-history-svc")]["spec"]["template"]["spec"]
    db = objects[("StatefulSet", "chat-history-postgresql")]["spec"]["template"]["spec"]
    db_env = _env(db["containers"][0])
    db_secret = next(v["secret"]["secretName"] for v in db["volumes"] if "secret" in v)
    ports = [p["port"] for p in objects[("Service", "chat-history-postgresql")]["spec"]["ports"]]

    service = _env(next(c for c in pod["containers"] if c["name"] == "chat-history-svc"))
    assert ("Service", service["CHAT_HISTORY_POSTGRES_HOST"]) in objects
    assert int(service["CHAT_HISTORY_POSTGRES_PORT"]) in ports
    assert service["CHAT_HISTORY_DATABASE_NAME"] == db_env["POSTGRES_DB"]
    assert service["CHAT_HISTORY_POSTGRES_USER"] == db_env["POSTGRES_USER"]
    assert service["CHAT_HISTORY_POSTGRES_PASSWORD"]["secretKeyRef"]["name"] == db_secret

    wait = _env(next(c for c in pod["initContainers"] if c["name"] == "wait-for-postgresql"))
    assert wait == {k: v for k, v in service.items()
                    if k.startswith("CHAT_HISTORY_") and k != "CHAT_HISTORY_POSTGRES_PASSWORD"}
