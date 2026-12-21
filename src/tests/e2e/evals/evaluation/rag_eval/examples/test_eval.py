#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (C) 2024-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
import logging
from pathlib import Path
from unittest.mock import patch, MagicMock

import allure
import pytest

import eval_multihop

logger = logging.getLogger(__name__)

CORPUS_FILE = "tmp_corpus.txt"

RETRIEVAL_FLOORS = {
    "avg. Hits@10": 0.3,
    "avg. MRR@10": 0.2,
    "avg. Hits@10_retrieved": 0.3,
}
MIN_RERANKED_QUERY_RATIO = 0.5
MIN_VALID_ANSWER_RATIO = 0.9


def main_run(args_mock):
    """Run eval_multihop.main() with the given flags and return its results."""
    with patch('sys.argv', ['script_name']):
        real_args = eval_multihop.args_parser()

    for key, value in vars(args_mock).items():
        setattr(real_args, key, value)

    with patch('eval_multihop.argparse.ArgumentParser') as mock_parser:
        mock_parser = mock_parser.return_value
        mock_parser.parse_args.return_value = real_args
        return eval_multihop.main()


def ratio(results, predicate):
    """Return the share of results for which predicate holds, rounded to two decimals."""
    return round(sum(1 for r in results if predicate(r)) / len(results), 2) if results else 0.0


def assert_floors(title, evaluation, extra_metrics, floors):
    """Publish the metrics in the Allure description and fail if any is below its floor.

    The floors are sanity limits set far below the values of a healthy deployment, so they
    catch a broken pipeline (for example an empty knowledge base) rather than small changes
    between models or hosts.
    """
    assert evaluation and evaluation.get("results"), f"{title}: evaluation returned no results"
    overall = {**evaluation["overall"], **extra_metrics}
    rows = ["| Metric | Value | Floor |", "|---|---|---|"]
    rows += [f"| {name} | {value} | {floors.get(name, '')} |" for name, value in overall.items()]
    allure.dynamic.description(f"**{title}**\n\n" + "\n".join(rows))
    violations = [
        f"{name} = {overall.get(name)} (floor {floor})"
        for name, floor in floors.items()
        if overall.get(name) is None or overall[name] < floor
    ]
    assert not violations, f"{title} below floor: " + "; ".join(violations)


def assert_retrieval_floors(retrieval):
    """Check the retrieval metrics and the share of queries the reranker returned documents for."""
    retrieval = retrieval or {}
    reranked = ratio(retrieval.get("results", []), lambda r: r["log"]["num_reranked_documents"] > 0)
    assert_floors(
        "Retrieval metrics",
        retrieval,
        {"queries with reranked documents": reranked},
        {**RETRIEVAL_FLOORS, "queries with reranked documents": MIN_RERANKED_QUERY_RATIO},
    )


@pytest.fixture(scope="module")
def multihop_corpus(edp_helper):
    """Ingest the MultiHop corpus once for this module and remove it at module teardown.

    The fixture is module-scoped, so pytest sets it up before the function-scoped autouse
    edp_cleanup_after_test takes its snapshot of EDP files. The corpus is therefore in that
    snapshot and survives the cleanup after each test, which would otherwise delete it right
    after ingestion and leave the metric tests querying an empty knowledge base.
    """
    files_before = edp_helper.list_files()
    assert files_before.status_code == 200, f"Failed to list EDP files: {files_before.text}"
    ids_before = {f["id"] for f in files_before.json()}

    main_run(MagicMock(ingest_docs=True))

    files = edp_helper.list_files().json()
    corpus = next((f for f in files if f["object_name"] == CORPUS_FILE), None)
    assert corpus is not None, f"{CORPUS_FILE} not found in EDP after ingestion"
    assert corpus["status"] == "ingested", f"{CORPUS_FILE} has status {corpus['status']}, expected ingested"
    yield corpus
    edp_helper.cleanup_all_files_and_links(file_ids_to_keep=ids_before)


def test_ingest_docs(multihop_corpus):
    """Ingest the MultiHop corpus and check that EDP split it into chunks"""
    assert multihop_corpus["chunks_total"] > 0, f"{CORPUS_FILE} was ingested with no chunks"


@pytest.mark.usefixtures("multihop_corpus", "allure_attach_output")
def test_generation_metrics():
    """Generate answers for the MultiHop queries and check that nearly all of them are answered"""
    generation = main_run(MagicMock(generation_metrics=True)).get("generation") or {}
    answered = ratio(generation.get("results", []), lambda r: r["valid"])
    assert_floors(
        "Generation metrics",
        generation,
        {"queries with an answer": answered},
        {"queries with an answer": MIN_VALID_ANSWER_RATIO},
    )


@pytest.mark.usefixtures("multihop_corpus", "allure_attach_output")
def test_retrieval_metrics():
    """Retrieve documents for the MultiHop queries and check the retrieval metrics against their floors"""
    assert_retrieval_floors(main_run(MagicMock(retrieval_metrics=True)).get("retrieval"))


@pytest.mark.usefixtures("multihop_corpus", "allure_attach_output")
def test_retrieval_metrics_with_skip_normalize():
    """Run retrieval metrics with skip_normalize and check them against their floors"""
    assert_retrieval_floors(main_run(MagicMock(retrieval_metrics=True, skip_normalize=True)).get("retrieval"))


@pytest.mark.skip("RAGAs metric requires additional components")
@pytest.mark.usefixtures("multihop_corpus")
def test_ragas_metrics():
    args = MagicMock(ragas_metrics=True)
    main_run(args)


@pytest.fixture
def allure_attach_output():
    yield
    logger.info("allure_attach_output fixture called")
    target_dir = Path("./output/")
    if not target_dir.exists():
        logger.warning("./output dir not exists")
        return

    for file_path in target_dir.iterdir():
        logger.info(f"attaching file to allure: {file_path}")
        if file_path.is_file():
            allure.attach.file(str(file_path), name=file_path.name, extension=file_path.suffix.lstrip("."))
