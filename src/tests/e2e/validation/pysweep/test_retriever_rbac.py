# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import allure
import pytest

from tests.e2e.benchmarks.chatqna.pysweep.properties.retriever_rbac import RetrieverRbac, rollout_complete


@pytest.fixture
def retriever_rbac_property():
    return RetrieverRbac()


@pytest.fixture
def restore_retriever_rbac(retriever_rbac_property):
    original = retriever_rbac_property.read()
    yield original
    retriever_rbac_property.apply(original)
    retriever_rbac_property.wait_until_ready(original)


@allure.feature("pysweep")
def test_read_returns_bool(retriever_rbac_property):
    assert isinstance(retriever_rbac_property.read(), bool)


@allure.feature("pysweep")
def test_apply_rolls_the_retriever_to_the_desired_value(retriever_rbac_property, restore_retriever_rbac):
    desired = not restore_retriever_rbac

    retriever_rbac_property.apply(desired)
    retriever_rbac_property.wait_until_ready(desired)

    assert retriever_rbac_property.read() is desired
    assert rollout_complete(retriever_rbac_property._deployment())


@allure.feature("pysweep")
def test_apply_is_idempotent(retriever_rbac_property, restore_retriever_rbac):
    current = restore_retriever_rbac
    retriever_rbac_property.apply(current)
    retriever_rbac_property.wait_until_ready(current, timeout=60)
    assert retriever_rbac_property.is_satisfied(current)
