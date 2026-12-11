# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import allure
import pytest

from tests.e2e.benchmarks.chatqna.pysweep import pysweep_bench as psb
from tests.e2e.benchmarks.chatqna.pysweep.cluster import model_catalog
from tests.e2e.benchmarks.chatqna.pysweep.config import load_config
from tests.e2e.benchmarks.chatqna.pysweep.properties.llm_model import LlmModel

# A swap redeploys the LLM for a long time, so these stay read-only.


@pytest.fixture
def llm_model_property(pysweep_kubernetes_access):
    return LlmModel()


@allure.feature("pysweep")
def test_read_returns_a_catalog_llm(llm_model_property):
    assert llm_model_property.read() in model_catalog.llm_names(model_catalog.deploy_catalog_path())


@allure.feature("pysweep")
def test_the_gmconnector_names_the_served_model_or_nothing(llm_model_property):
    assert llm_model_property.declared() in (None, llm_model_property.read())


@allure.feature("pysweep")
def test_preflight_accepts_the_served_model(llm_model_property):
    config = load_config({
        "client": {
            "question_file": "../questions-short.csv", "concurrency": 1, "duration": "1m",
            "worker_startup_delay": "0s", "failures_allowed": 1, "input_tokens": 0,
            "warmup_requests": 1, "processes": 0, "ramp": "2s",
        },
        "llms": {"model": llm_model_property.read()},
    })
    psb.llm_model_verify(config)
