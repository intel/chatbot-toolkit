#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Render the gmc chart's guard manifests with `helm template`: with hpa_enabled, a KEDA
ScaledObject per guard on its request latency in Prometheus; none with
keda.prometheus.bearerAuth (OpenShift), where the guards keep their replicas. Skipped
where helm is not installed, except in CI, where the tox env installs it.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

_CHART = Path(__file__).resolve().parents[4] / "deployment" / "components" / "gmc"
_GUARDS = {"in-guard-usvc.yaml": ("in-guard", "input-scan-svc"), "out-guard-usvc.yaml": ("out-guard", "output-scan-svc")}

pytestmark = pytest.mark.skipif(shutil.which("helm") is None and not os.environ.get("CI"),
                                reason="helm is not installed")


@pytest.fixture(scope="module", autouse=True)
def _dependencies():
    subprocess.run(["helm", "dependency", "build", "--skip-refresh", str(_CHART)], check=True, capture_output=True)


def _manifests(*values):
    """The objects the GMC controller applies, from the gmc-config ConfigMap, by file."""
    args = ["helm", "template", "g", str(_CHART), "-n", "chatqna", "--set", "chat_history.enabled=false"]
    for value in values:
        args += ["--set", value]
    out = subprocess.run(args, check=True, capture_output=True, text=True).stdout
    config = next(d for d in yaml.safe_load_all(out) if d and d["kind"] == "ConfigMap" and "in-guard-usvc.yaml" in d.get("data", {}))
    return {f: [m for m in yaml.safe_load_all(config["data"][f]) if m] for f in _GUARDS}


def _scaling(manifests):
    return {f: [m for m in docs if m["kind"] in ("ScaledObject", "HorizontalPodAutoscaler")] for f, docs in manifests.items()}


def test_hpa_disabled_renders_nothing():
    assert all(not s for s in _scaling(_manifests("hpa_enabled=false")).values())


def test_guard_scaled_objects():
    for f, objects in _scaling(_manifests("hpa_enabled=true", "namespace=rag", "services.out-guard-usvc.hpa.averageValue=2")).items():
        name, service = _GUARDS[f]
        [scaled] = objects
        assert (scaled["kind"], scaled["metadata"]["name"]) == ("ScaledObject", name)
        [trigger] = scaled["spec"]["triggers"]
        assert trigger["type"] == "prometheus" and trigger["metricType"] == "AverageValue"
        assert "authenticationRef" not in trigger
        assert f'service="{service}",namespace="rag"' in trigger["metadata"]["query"]
        assert trigger["metadata"]["threshold"] == ("2" if name == "out-guard" else "1")
        up = scaled["spec"]["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]["scaleUp"]
        assert up["stabilizationWindowSeconds"] == (60 if name == "out-guard" else 30)


def test_bearer_auth_leaves_the_guards_unscaled():
    scaling = _scaling(_manifests("hpa_enabled=true", "keda.prometheus.bearerAuth=true"))
    assert all(not s for s in scaling.values())
