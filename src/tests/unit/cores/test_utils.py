# Copyright (C) 2024-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import pytest

from comps.cores.utils.utils import document_title


@pytest.mark.parametrize("metadata, expected", [
    ({"file_title": "Annual Report v1.2", "filename": "report.pdf"}, "Annual Report v1.2"),
    ({"filename": "Veldrix Tormanheim - Project Nexus.txt"}, "Veldrix Tormanheim - Project Nexus"),
    ({"bucket_name": "default", "object_name": "folder/Project Nexus.txt"}, "Project Nexus"),
    ({"url": "https://example.com/"}, ""),
    ({}, ""),
])
def test_document_title(metadata, expected):
    assert document_title(metadata) == expected
