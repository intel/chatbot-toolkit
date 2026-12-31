# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging

import allure
import pytest
from tests.e2e.benchmarks.chatqna.pysweep.cluster.served_model import LLMInferenceService, ServedModel
from tests.e2e.benchmarks.chatqna.pysweep.cluster.served_tokenizer import fetch_tokenizer
from tests.e2e.validation.buildcfg import cfg
from tests.e2e.validation.constants import LLM_INFERENCE_NAMESPACE

logger = logging.getLogger(__name__)


@pytest.fixture(scope="module")
def observed_model(pysweep_kubernetes_access):
    # ServedModel reads the llm-usvc pods of the chatqna namespace.
    if cfg.get("pipeline_type") != "chatqna":
        pytest.skip(f"Needs a chatqna LLM service; pipeline_type is {cfg.get('pipeline_type')!r}")
    model = ServedModel().read()
    logger.info("Deployment observed serving model %r.", model)
    return model


@allure.feature("pysweep")
def test_read_returns_the_served_model_name(observed_model):
    assert observed_model
    assert observed_model == observed_model.strip()


@allure.feature("pysweep")
def test_the_served_model_tokenizer_loads_from_its_model_server(observed_model, tmp_path):
    from transformers import AutoTokenizer

    tokenizer = fetch_tokenizer(observed_model, tmp_path)
    assert AutoTokenizer.from_pretrained(str(tokenizer.path)).encode("Hello", add_special_tokens=False)


@allure.feature("pysweep")
def test_the_served_model_is_a_ready_llminferenceservice(observed_model):
    llmisvc = LLMInferenceService.get(observed_model, namespace=LLM_INFERENCE_NAMESPACE)
    conditions = (llmisvc.raw.get("status", {}) or {}).get("conditions", []) or []
    assert any(
        cond.get("type") == "Ready" and cond.get("status") == "True" for cond in conditions
    ), f"{observed_model} is not Ready; conditions: {conditions}"
