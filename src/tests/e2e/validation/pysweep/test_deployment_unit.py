# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import base64
from types import SimpleNamespace

import allure
import kr8s
import pytest
import requests

from tests.e2e.benchmarks.chatqna.pysweep import pysweep_bench as psb
from tests.e2e.benchmarks.chatqna.pysweep.cluster import deployment as dep
from tests.e2e.benchmarks.chatqna.pysweep.config import load_config
from tests.e2e.benchmarks.chatqna.pysweep.pre_bench import seed
from tests.e2e.benchmarks.chatqna.pysweep.properties.base import Plane, PropertyReadError
from tests.e2e.validation.buildcfg import cfg
from tests.e2e.validation.pysweep.test_pysweep_bench_unit import _client


class Cluster:
    def __init__(self, hosts=("keycloak.box.example",), backend_ready=1):
        self.hosts = list(hosts)
        self.backend_ready = backend_ready
        self.secret = {"KEYCLOAK_CHATTOOL_ADMIN_USERNAME": "chattool-admin", "KEYCLOAK_CHATTOOL_ADMIN_PASSWORD": 'p"w'}


@pytest.fixture
def cluster(monkeypatch):
    state = Cluster()

    def route(name, namespace=None):
        assert (namespace, name) == (dep.KEYCLOAK_NAMESPACE, dep.KEYCLOAK_ROUTE)
        return SimpleNamespace(raw={"spec": {"hostnames": state.hosts}})

    def backend(name, namespace=None):
        if state.backend_ready is None:
            raise kr8s.NotFoundError("edp-backend")
        return SimpleNamespace(raw={"status": {"readyReplicas": state.backend_ready}})

    def secret(name, namespace=None):
        assert (namespace, name) == (dep.KEYCLOAK_NAMESPACE, dep.CREDENTIALS_SECRET)
        return SimpleNamespace(raw={"data": {k: base64.b64encode(v.encode()).decode() for k, v in state.secret.items()}})

    monkeypatch.setattr(dep.HTTPRoute, "get", staticmethod(route))
    monkeypatch.setattr(dep.kr8s.objects.Deployment, "get", staticmethod(backend))
    monkeypatch.setattr(dep.kr8s.objects.Secret, "get", staticmethod(secret))
    dep.configure()
    yield state
    dep.configure()


@allure.feature("pysweep")
def test_the_domain_comes_from_the_keycloak_route(cluster):
    assert dep.discover_base_domain() == "box.example"


@allure.feature("pysweep")
def test_a_route_without_a_keycloak_host_names_the_override(cluster):
    cluster.hosts = ["other.box.example"]
    with pytest.raises(dep.DeploymentDiscoveryError, match="--domain"):
        dep.discover_base_domain()


@allure.feature("pysweep")
@pytest.mark.parametrize("ready, expected", [(1, True), (0, False), (None, False)])
def test_edp_is_enabled_when_its_backend_is_ready(cluster, ready, expected):
    cluster.backend_ready = ready
    assert dep.discover_edp_enabled() is expected


@allure.feature("pysweep")
def test_overrides_win_and_are_recorded(cluster):
    config = dep.discover(domain="split.dns", edp=False)
    assert (config.base_domain_name, config.edp_enabled) == ("split.dns", False)
    assert config.provenance()["base_domain_name"] == {"value": "split.dns", "source": "override"}
    assert config.provenance()["edp_enabled"] == {"value": False, "source": "override"}


@allure.feature("pysweep")
def test_deployment_config_fills_the_suite_cfg_once(cluster, monkeypatch):
    calls = []
    real = dep.discover
    monkeypatch.setattr(dep, "discover", lambda **kw: calls.append(kw) or real(**kw))
    dep.configure(domain=None, edp=None)
    dep.deployment_config()
    dep.deployment_config()
    assert len(calls) == 1
    assert (cfg["base_domain_name"], cfg["edp_enabled"]) == ("box.example", True)


@allure.feature("pysweep")
def test_credentials_come_from_the_secret_verbatim(cluster):
    assert dep.chattool_credentials()["KEYCLOAK_CHATTOOL_ADMIN_PASSWORD"] == 'p"w'


@allure.feature("pysweep")
def test_the_main_flags_reach_discovery():
    args = psb.parse_args(["--sweep", "s.yaml", "--domain", "split.dns", "--no-edp"])
    assert (args.domain, args.edp) == ("split.dns", False)
    assert psb.parse_args(["--sweep", "s.yaml"]).edp is None


class _Helper:
    chattool_admin_username = "chattool-admin"
    erag_auth_domain = "https://keycloak.box.example"

    def __init__(self, error=None):
        self.error = error

    @property
    def access_token(self):
        if self.error:
            raise self.error
        return "token"


@pytest.fixture
def helper(monkeypatch):
    from tests.e2e.benchmarks.chatqna.pysweep.cluster import auth

    holder = SimpleNamespace(helper=_Helper())
    monkeypatch.setattr(auth, "keycloak_helper", lambda: holder.helper)
    return holder


@allure.feature("pysweep")
def test_credentials_are_checked_by_minting_a_token(helper):
    psb.credentials_verify([])


@allure.feature("pysweep")
def test_a_pending_required_action_is_named(helper):
    helper.helper = _Helper(RuntimeError("Account is not fully set up"))
    with pytest.raises(psb.PreflightError, match="'chattool-admin'.*Account is not fully set up.*UPDATE_PASSWORD"):
        psb.credentials_verify([])


def _http_error(status, body):
    response = requests.Response()
    response.status_code = status
    response._content = body.encode()
    return requests.exceptions.HTTPError(f"{status} Client Error", response=response)


@allure.feature("pysweep")
def test_keycloaks_own_reason_is_in_the_error(helper):
    helper.helper = _Helper(_http_error(400, '{"error": "invalid_grant", "error_description": "Account is not fully set up"}'))
    with pytest.raises(psb.PreflightError, match="HTTP 400, 'Account is not fully set up'.*UPDATE_PASSWORD"):
        psb.credentials_verify([])


@allure.feature("pysweep")
@pytest.mark.parametrize("body, reason", [
    ('{"error": "invalid_grant"}', "HTTP 401, 'invalid_grant'"),
    ("<html>bad gateway</html>", "HTTP 401"),
])
def test_the_reason_falls_back_to_the_error_code_and_status(body, reason):
    assert psb.keycloak_reason(_http_error(401, body)) == reason


@allure.feature("pysweep")
def test_an_unreachable_keycloak_points_at_dns_not_the_password(helper):
    helper.helper = _Helper(requests.exceptions.ConnectionError("Name or service not known"))
    with pytest.raises(psb.PreflightError, match="cannot reach https://keycloak.box.example.*--domain") as raised:
        psb.credentials_verify([])
    assert "password" not in str(raised.value)


@allure.feature("pysweep")
def test_the_helpers_own_error_log_is_silenced_during_the_check(helper, caplog):
    import logging

    class LoggingHelper(_Helper):
        @property
        def access_token(self):
            logging.getLogger("tests.e2e.helpers.keycloak_helper").error("Check /etc/hosts")
            raise _http_error(401, '{"error_description": "Invalid user credentials"}')

    helper.helper = LoggingHelper()
    with caplog.at_level("ERROR"), pytest.raises(psb.PreflightError, match="Invalid user credentials"):
        psb.credentials_verify([])
    assert "/etc/hosts" not in caplog.text
    assert not logging.getLogger("tests.e2e.helpers.keycloak_helper").disabled


@allure.feature("pysweep")
def test_a_bearer_file_skips_the_credentials_check(monkeypatch):
    from tests.e2e.benchmarks.chatqna.pysweep.cluster import auth

    monkeypatch.setattr(auth, "keycloak_helper", lambda: pytest.fail("no token needed with -b"))
    psb.credentials_verify(["-b", "uat.txt"])


class Knob:
    plane = Plane.RUNTIME_API
    log = []
    value = 1024
    fail_apply = False

    def __init__(self, client):
        pass

    def read(self):
        return Knob.value

    def apply(self, value):
        if Knob.fail_apply:
            raise RuntimeError("fingerprint down")
        Knob.log.append(("apply", value))

    def wait_until_ready(self, value):
        Knob.log.append(("wait", value))


@pytest.fixture
def knob(monkeypatch):
    monkeypatch.setattr(Knob, "log", [])
    monkeypatch.setattr(Knob, "fail_apply", False)
    cfg_ = load_config(_client())
    monkeypatch.setattr(type(cfg_), "iter_settings", lambda self: iter([("llms.max_new_tokens", Knob, [128])]))
    return cfg_


@allure.feature("pysweep")
def test_runtime_knobs_are_restored_after_the_sweep(knob):
    with psb.runtime_settings_restored(knob, None) as outcome:
        Knob.log.append(("sweep",))
    assert Knob.log == [("sweep",), ("apply", 1024), ("wait", 1024)]
    assert outcome.ok


@allure.feature("pysweep")
def test_a_failed_runtime_restore_is_reported(knob):
    Knob.fail_apply = True
    with psb.runtime_settings_restored(knob, None) as outcome:
        pass
    assert not outcome.ok


@allure.feature("pysweep")
def test_an_unreadable_knob_stops_the_sweep_before_it_starts(knob, monkeypatch):
    def unreadable(self):
        raise PropertyReadError("fingerprint down")

    monkeypatch.setattr(Knob, "read", unreadable)
    with pytest.raises(psb.SweepError, match="cannot record"):
        with psb.runtime_settings_restored(knob, None):
            pytest.fail("the sweep must not start")


@allure.feature("pysweep")
def test_result_csvs_get_a_header_the_parser_skips(tmp_path):
    from tests.e2e.benchmarks.chatqna.pysweep.results import read_requests

    path = tmp_path / "bench.csv"
    path.write_text("128,128,0.8,6.9,,200\n")
    psb.add_csv_header(path)
    assert path.read_text().splitlines()[0] == psb.CSV_HEADER.strip()
    assert len(read_requests(path)) == 1


@allure.feature("pysweep")
def test_an_already_large_vector_db_is_called_out(caplog, monkeypatch):
    state = SimpleNamespace(vectors=1_023_780, files={"a": 1}, failed=0)
    monkeypatch.setattr(seed, "wait_until_idle", lambda edp, sleep=None, clock=None: state)
    with caplog.at_level("INFO"):
        assert seed.seed(50_000, edp=None, documents=lambda: pytest.fail("nothing to seed")) is state
    assert "nothing to seed" in caplog.text
    assert "20.5x the requested 50000" in caplog.text
