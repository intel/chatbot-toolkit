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
from tests.e2e.helpers.api_request_helper import CustomPortForward
from tests.e2e.validation.buildcfg import cfg

logger = logging.getLogger(__name__)

RETRIEVAL_FLOORS = {
    "avg. Hits@10": 0.6,
    "avg. MRR@10": 0.56,
    "avg. Hits@10_retrieved": 0.62,
}
MIN_RERANKED_QUERY_RATIO = 0.5
MIN_VALID_ANSWER_RATIO = 0.9

RAGAS_QUERY_LIMIT = 20
RAGAS_FLOORS = {
    "context_precision": 0.25,
    "context_recall": 0.4,
    "faithfulness": 0.4,
}
MODEL_SERVER_PORT = 8000


def main_run(args_mock):
    with patch('sys.argv', ['script_name']):
        real_args = eval_multihop.args_parser()

    for key, value in vars(args_mock).items():
        setattr(real_args, key, value)

    with patch('eval_multihop.argparse.ArgumentParser') as mock_parser:
        mock_parser = mock_parser.return_value
        mock_parser.parse_args.return_value = real_args
        return eval_multihop.main()


def ratio(results, predicate):
    return round(sum(1 for r in results if predicate(r)) / len(results), 2) if results else 0.0


def assert_floors(title, evaluation, extra_metrics, floors):
    assert evaluation and evaluation.get("results"), f"{title}: evaluation returned no results"
    overall = {**evaluation["overall"], **extra_metrics}
    rows = ["| Metric | Value | Floor |", "|---|---|---|"]
    rows += [f"| {name} | {value} | {floors.get(name, '')} |" for name, value in overall.items()]
    allure.dynamic.description(f"**{title}**\n\n" + "\n".join(rows))
    violations = [
        f"{name} = {overall.get(name)} (floor {floor})"
        for name, floor in floors.items()
        if overall.get(name) is None or not overall[name] >= floor
    ]
    assert not violations, f"{title} below floor: " + "; ".join(violations)


def assert_retrieval_floors(retrieval):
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
    """Module-scoped so it is set up before the function-scoped autouse edp_cleanup_after_test snapshot and survives it."""
    files_before = edp_helper.list_files()
    assert files_before.status_code == 200, f"Failed to list EDP files: {files_before.text}"
    ids_before = {f["id"] for f in files_before.json()}

    try:
        main_run(MagicMock(ingest_docs=True))

        files = edp_helper.list_files().json()
        corpus = next((f for f in files if f["object_name"] == eval_multihop.CORPUS_FILE), None)
        assert corpus is not None, f"{eval_multihop.CORPUS_FILE} not found in EDP after ingestion"
        assert corpus["status"] == "ingested", f"{eval_multihop.CORPUS_FILE} has status {corpus['status']}, expected ingested"
        yield corpus
    finally:
        edp_helper.cleanup_all_files_and_links(file_ids_to_keep=ids_before)


def test_ingest_docs(multihop_corpus):
    assert multihop_corpus["chunks_total"] > 0, f"{eval_multihop.CORPUS_FILE} was ingested with no chunks"


@pytest.mark.usefixtures("multihop_corpus", "allure_attach_output")
def test_generation_metrics():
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
    assert_retrieval_floors(main_run(MagicMock(retrieval_metrics=True)).get("retrieval"))


@pytest.mark.usefixtures("multihop_corpus", "allure_attach_output")
def test_retrieval_metrics_with_skip_normalize():
    assert_retrieval_floors(main_run(MagicMock(retrieval_metrics=True, skip_normalize=True)).get("retrieval"))


@pytest.fixture
def judge_endpoints():
    """Port-forward the deployed LLM, used as the RAGAS judge, and the deployed embedding model."""
    namespace = cfg.get("inference_namespace", "llm-inference")
    models = {model["role"]: model["name"] for model in cfg.get("inference_models", [])}
    selector = "app.kubernetes.io/name={},kserve.io/component=workload"
    with CustomPortForward(MODEL_SERVER_PORT, namespace, selector.format(models["llm"])) as llm, \
            CustomPortForward(MODEL_SERVER_PORT, namespace, selector.format(models["embedding"])) as embedding:
        yield f"http://127.0.0.1:{llm.local_port}", f"http://127.0.0.1:{embedding.local_port}/v1/embeddings"


@pytest.mark.usefixtures("multihop_corpus", "allure_attach_output")
def test_ragas_metrics(judge_endpoints):
    llm_judge_endpoint, embedding_endpoint = judge_endpoints
    args = MagicMock(
        ragas_metrics=True,
        limits=RAGAS_QUERY_LIMIT,
        llm_judge_endpoint=llm_judge_endpoint,
        embedding_endpoint=embedding_endpoint,
    )
    assert_floors("RAGAS metrics", main_run(args).get("ragas"), {}, RAGAS_FLOORS)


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
