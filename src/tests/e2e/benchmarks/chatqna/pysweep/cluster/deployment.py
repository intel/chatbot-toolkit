# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import base64
import logging
from dataclasses import dataclass, field

import kr8s
from kr8s.objects import APIObject

from tests.e2e.validation.buildcfg import cfg

logger = logging.getLogger(__name__)

KEYCLOAK_NAMESPACE = "keycloak"
KEYCLOAK_ROUTE = "keycloak"
KEYCLOAK_HOST_PREFIX = "keycloak."
CREDENTIALS_SECRET = "chattool-credentials"
EDP_NAMESPACE = "edp"
EDP_BACKEND = "edp-backend"
CLUSTER, OVERRIDE = "cluster", "override"


class DeploymentDiscoveryError(Exception):
    """Raised when a deployment setting cannot be read from the cluster."""


class HTTPRoute(APIObject):
    kind = "HTTPRoute"
    version = "gateway.networking.k8s.io/v1"
    endpoint = "httproutes"
    plural = "httproutes"
    singular = "httproute"
    namespaced = True


@dataclass
class DeploymentConfig:
    """The deployment's settings pysweep needs, read from the cluster the kubeconfig points at."""

    base_domain_name: str
    edp_enabled: bool
    sources: dict[str, str] = field(default_factory=dict)

    def provenance(self) -> dict:
        """``{setting: {value, source}}`` for the results' metadata."""
        return {
            name: {"value": getattr(self, name), "source": source} for name, source in self.sources.items()
        }


def discover_base_domain() -> str:
    """``keycloak.<domain>`` is always published, so its HTTPRoute names the domain."""
    try:
        route = HTTPRoute.get(KEYCLOAK_ROUTE, namespace=KEYCLOAK_NAMESPACE)
    except Exception as exc:  # noqa: BLE001
        raise DeploymentDiscoveryError(
            f"Cannot read HTTPRoute {KEYCLOAK_NAMESPACE}/{KEYCLOAK_ROUTE} to find the domain ({exc}); "
            "pass --domain."
        ) from exc
    hosts = route.raw.get("spec", {}).get("hostnames") or []
    host = next((h for h in hosts if h.startswith(KEYCLOAK_HOST_PREFIX)), None)
    if host is None:
        raise DeploymentDiscoveryError(
            f"HTTPRoute {KEYCLOAK_NAMESPACE}/{KEYCLOAK_ROUTE} has no {KEYCLOAK_HOST_PREFIX}<domain> hostname "
            f"({hosts}); pass --domain."
        )
    return host.removeprefix(KEYCLOAK_HOST_PREFIX)


def discover_edp_enabled() -> bool:
    """EDP counts as enabled when its backend is deployed and Ready."""
    try:
        backend = kr8s.objects.Deployment.get(EDP_BACKEND, namespace=EDP_NAMESPACE)
    except kr8s.NotFoundError:
        return False
    except Exception as exc:  # noqa: BLE001
        raise DeploymentDiscoveryError(
            f"Cannot read Deployment {EDP_NAMESPACE}/{EDP_BACKEND} ({exc}); pass --edp or --no-edp."
        ) from exc
    return (backend.raw.get("status", {}).get("readyReplicas") or 0) > 0


def discover(domain: str | None = None, edp: bool | None = None) -> DeploymentConfig:
    """Read the deployment from the cluster; ``domain`` / ``edp`` override discovery."""
    sources = {}
    if domain:
        sources["base_domain_name"] = OVERRIDE
    else:
        domain = discover_base_domain()
        sources["base_domain_name"] = CLUSTER
    if edp is None:
        edp = discover_edp_enabled()
        sources["edp_enabled"] = CLUSTER
    else:
        sources["edp_enabled"] = OVERRIDE
    return DeploymentConfig(domain, edp, sources)


_overrides: dict = {}
_current: DeploymentConfig | None = None


def configure(domain: str | None = None, edp: bool | None = None) -> None:
    """Set the command-line overrides; the next ``deployment_config()`` rediscovers."""
    global _current
    _overrides.clear()
    _overrides.update(domain=domain, edp=edp)
    _current = None


def deployment_config() -> DeploymentConfig:
    """The discovered settings, also put into the suite's ``cfg`` that the e2e helpers read."""
    global _current
    if _current is None:
        _current = discover(**_overrides)
        cfg.update(
            base_domain_name=_current.base_domain_name,
            edp_enabled=_current.edp_enabled,
        )
        logger.info(
            "Deployment: %s",
            ", ".join(f"{name}={value['value']} ({value['source']})" for name, value in _current.provenance().items()),
        )
    return _current


def chattool_credentials() -> dict[str, str]:
    """The ChatbotToolkit users' credentials from the Secret the Keycloak configurator writes."""
    try:
        secret = kr8s.objects.Secret.get(CREDENTIALS_SECRET, namespace=KEYCLOAK_NAMESPACE)
    except Exception as exc:  # noqa: BLE001
        raise DeploymentDiscoveryError(
            f"Cannot read Secret {KEYCLOAK_NAMESPACE}/{CREDENTIALS_SECRET} with the ChatbotToolkit users' "
            f"credentials ({exc})."
        ) from exc
    return {key: base64.b64decode(value).decode() for key, value in (secret.raw.get("data") or {}).items()}
