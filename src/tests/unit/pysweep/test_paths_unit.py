# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import allure

from tests.e2e.benchmarks.chatqna.pysweep.provenance import paths


@allure.feature("pysweep")
def test_repo_root_is_the_checkout():
    assert (paths.REPO_ROOT / "src" / "tests" / "e2e").is_dir()
    assert (paths.REPO_ROOT / "deployment").is_dir()
