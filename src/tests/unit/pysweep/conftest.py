# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import pytest

from tests.e2e.benchmarks.chatqna.pysweep.cluster import deployment
from tests.e2e.validation.buildcfg import cfg


@pytest.fixture(autouse=True)
def isolate_suite_cfg():
    """Give every test the suite's cfg back as it found it.

    deployment_config() writes the domain it discovers into the cfg the e2e helpers read,
    and these tests discover fake clusters, so a test that runs after one of them would
    otherwise see a domain that does not exist.
    """
    saved = dict(cfg)
    yield
    cfg.clear()
    cfg.update(saved)
    deployment.configure()
