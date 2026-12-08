# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Name the vector store a deployed vector_databases Helm release runs."""

# The chart has no store default: Redis and Milvus are selected by vectorStore,
# pgvector and mssql by their own enabled flag.
_ENABLED_STORES = ("pgvector", "milvus", "mssql")


def deployed_vector_store(values):
    """Return the store named by the release's user-supplied values, or '' if none."""
    values = values or {}
    store = str(values.get("vectorStore") or "").strip()
    if store:
        return store
    for name in _ENABLED_STORES:
        section = values.get(name)
        if isinstance(section, dict) and str(section.get("enabled")).lower() == "true":
            return name
    return ""


class FilterModule:
    def filters(self):
        return {"deployed_vector_store": deployed_vector_store}
