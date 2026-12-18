# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import logging
import time

import kr8s

from ..provenance.paths import REPO_ROOT

logger = logging.getLogger(__name__)

# The probe app_inference_models runs before calculate_replicas.py.
PROBE_SCRIPT = REPO_ROOT / "deployment/roles/app_inference_models/files/probe-node-topology.sh"
NAMESPACE = "kube-system"
NAME = "pysweep-topology-probe"
IMAGE = "busybox:1.36"
CONTAINER = "probe"
READY_TIMEOUT_S = 300.0
POLL_INTERVAL_S = 5.0


class TopologyError(Exception):
    """Raised when the nodes' CPU/NUMA/memory topology cannot be read."""


def daemonset_manifest(name: str = NAME, namespace: str = NAMESPACE, image: str = IMAGE) -> dict:
    """The role's probe DaemonSet: unprivileged busybox pods that only sleep."""
    labels = {"app.kubernetes.io/name": name, "app.kubernetes.io/component": "topology-probe"}
    container_security = {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "runAsNonRoot": True,
        "runAsUser": 65534,
        "capabilities": {"drop": ["ALL"]},
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": {"name": name, "namespace": namespace, "labels": labels},
        "spec": {
            "selector": {"matchLabels": {"app.kubernetes.io/name": name}},
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 65534,
                        "runAsGroup": 65534,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "containers": [{
                        "name": CONTAINER,
                        "image": image,
                        "imagePullPolicy": "IfNotPresent",
                        "command": ["sh", "-c", "sleep infinity"],
                        "securityContext": container_security,
                        "resources": {
                            "requests": {"cpu": "10m", "memory": "16Mi"},
                            "limits": {"cpu": "100m", "memory": "32Mi"},
                        },
                    }],
                    "restartPolicy": "Always",
                    "terminationGracePeriodSeconds": 1,
                },
            },
        },
    }


def _ready(pod) -> bool:
    status = pod.raw.get("status") or {}
    statuses = status.get("containerStatuses") or []
    return status.get("phase") == "Running" and bool(statuses) and all(s.get("ready") for s in statuses)


def probe_topology(clock=time.monotonic, sleep=time.sleep, api=kr8s) -> dict[str, dict]:
    """``{node: topology}`` in the shape calculate_replicas.py takes, read the way app_inference_models reads it."""
    try:
        script = PROBE_SCRIPT.read_text()
    except OSError as exc:
        raise TopologyError(f"Cannot read the topology probe {PROBE_SCRIPT}: {exc}") from exc
    daemonset = api.objects.DaemonSet(daemonset_manifest())
    try:
        if daemonset.exists():
            daemonset.delete()
            sleep(POLL_INTERVAL_S)
        daemonset.create()
        deadline = clock() + READY_TIMEOUT_S
        while True:
            daemonset.refresh()
            wanted = (daemonset.raw.get("status") or {}).get("desiredNumberScheduled", 0)
            pods = list(api.get("pods", namespace=NAMESPACE, label_selector={"app.kubernetes.io/name": NAME}))
            if wanted and len(pods) == wanted and all(_ready(pod) for pod in pods):
                break
            if clock() >= deadline:
                raise TopologyError(
                    f"Topology probe pods in ns/{NAMESPACE} not Ready after {READY_TIMEOUT_S:.0f}s "
                    f"({len(pods)} of {wanted})."
                )
            sleep(POLL_INTERVAL_S)
        topology = {}
        for pod in pods:
            result = pod.exec(["sh", "-c", script], container=CONTAINER)
            stdout = result.stdout.decode() if isinstance(result.stdout, bytes) else result.stdout
            topology[pod.raw["spec"]["nodeName"]] = json.loads(stdout)
    except TopologyError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise TopologyError(f"Topology probe failed: {exc}") from exc
    finally:
        try:
            daemonset.delete()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not delete DaemonSet %s/%s: %s", NAMESPACE, NAME, exc)
    logger.info("Node topology: %s", {node: {k: v for k, v in t.items() if k != "physical_cpus_per_numa"}
                                      for node, t in topology.items()})
    return topology
