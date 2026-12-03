# Copyright (C) 2024-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import asyncio
from asyncio import TimeoutError
import heapq
import json
from typing import Dict, List, Optional, TypedDict

import aiohttp
from aiohttp.client_exceptions import ClientResponseError
from docarray import DocList
from requests.exceptions import HTTPError, RequestException, Timeout

from comps.cores.mega.logger import get_erag_logger
from comps.cores.proto.docarray import PromptTemplateInput, SearchedDoc, TextDoc
from comps.cores.utils.utils import document_title


class RerankScoreItem(TypedDict):
    index: int
    score: float

RerankScoreResponse = List[RerankScoreItem]

logger = get_erag_logger(f"{__file__.split('comps/')[1].split('/', 1)[0]}_microservice")

SUPPORTED_MODEL_SERVERS = ["vllm", "nai"]

TRUNCATE_TO_MODEL_WINDOW = -1

class EragReranker:
    def __init__(self, service_endpoint: str, model_server: str, model_name: str = None, headers: Optional[Dict[str, str]] = None):
        """
         Initialize the EragReranker instance with the given parameter
        Sets up the reranker.

        Args:
            :param service_endpoint: the URL of the reranking service
            :param model_server: the model server type (e.g., 'vllm', 'nai')
            :param model_name: the model name (required for all supported model servers)
            :param headers: optional HTTP headers (e.g. Authorization) sent with every request

        Raises:
            ValueError: If the required param is missing or empty.
        """

        self._service_endpoint = service_endpoint
        self._model_server = model_server.lower()
        self._headers = headers if headers is not None else {}
        self._validate_config()

        if self._model_server == "vllm":
            if not model_name:
                raise ValueError("The 'RERANKING_MODEL_NAME' cannot be empty when using 'vllm' as the model server.")
            self._model_name = model_name
            self._service_endpoint = self._service_endpoint.rstrip('/') + '/score'
        elif self._model_server == "nai":
            if not model_name:
                raise ValueError("The 'RERANKING_MODEL_NAME' cannot be empty when using 'nai' as the model server.")
            self._model_name = model_name
            # NAI exposes the Cohere-style rerank API under /v1/rerank. The configured
            # endpoint is the API base (e.g. ".../enterpriseai"), matching the OpenAI
            # convention used by the embedding/LLM services.
            self._service_endpoint = self._service_endpoint.rstrip('/') + '/v1/rerank'

        self._validate()

        logger.info(
            f"Reranker model server is configured to send requests to service {self._service_endpoint}"
        )

    def _validate_config(self):
        """Validate the configuration values."""
        if not self._service_endpoint:
            raise ValueError("The 'RERANKING_SERVICE_ENDPOINT' cannot be empty.")

        if self._model_server not in SUPPORTED_MODEL_SERVERS:
            raise ValueError(f"Unsupported model server: {self._model_server}. Supported model servers: {SUPPORTED_MODEL_SERVERS}")

    def _validate(self):
        initial_query = "What is DL?"
        retrieved_docs = ["DL is not...", "DL is..."]
        asyncio.run(self._async_call_reranker(initial_query, retrieved_docs))
        logger.info("Reranker service is reachable and working.")

    async def run(self, input: SearchedDoc) -> PromptTemplateInput:
        """
        Asynchronously runs the reranking process based on the given input.
        Args:
            input (SearchedDoc): The input document containing the initial query and retrieved documents.
        Returns:
            PromptTemplateInput: The output document after reranking processing, cointaining the initial query and reranked documents.
        Raises:
            ValueError: If the initial query is empty or if top_n is less than 1.
            RequestException: If there is a connection error during the request to the reranking service.
            Exception: If there is any other error during the request to the reranking service.
        """

        # Although unlikely, ensure that 'user_prompt' is provided and not empty before proceeding.

        if not input.user_prompt.strip():
            logger.error("No initial query provided.")
            raise ValueError("Initial query cannot be empty.")

        # Check if retrieved_docs is not empty and all documents have non-empty 'text' fields
        if input.retrieved_docs and all(doc.text for doc in input.retrieved_docs):
            try:
                response_data = await self._score_with_titles(input.user_prompt, input.retrieved_docs)
                logger.debug(f"Received response from reranking service: {response_data}")
                best_response_list = self._filter_top_n(input.top_n, response_data, score_threshold=input.rerank_score_threshold)
                if len(best_response_list) != len(input.retrieved_docs):
                    logger.warning(f"Limiting the number of best responses to {len(best_response_list)} based on {len(input.retrieved_docs)} retrieved documents using max score of {input.rerank_score_threshold}.")
                logger.debug(f"Best responses after filtering: {best_response_list}")

            except TimeoutError as e:
                raise TimeoutError(e)
            except Timeout as e:
                raise Timeout(e)
            except RequestException as e:
                raise RequestException(e)
            except HTTPError as e:
                raise HTTPError(e)
            except ClientResponseError:
                raise
            except Exception as e:
                logger.error(f"Error during request to reranking service: {e}")
                raise Exception(f"Error during request to reranking service: {e}")

            if not response_data:
                logger.warning("No best responses found. Using all retrieved documents.")
                reranked_docs = input.retrieved_docs
            else:
                reranked_docs = DocList[TextDoc]()
                for best_response in best_response_list:
                    doc = input.retrieved_docs[best_response["index"]]
                    doc.metadata['reranker_score'] = best_response["score"]
                    reranked_docs.append(doc)
                logger.debug(f"Retrieved documents: {input.retrieved_docs}")
                logger.debug(f"Reranked documents via best responses: {reranked_docs}")
        else:
            logger.warning("No retrieved documents found")
            reranked_docs = DocList[TextDoc]()

        if input.sibling_docs:
            final_reranked_docs = self._combine_sibling_docs(reranked_docs, input.sibling_docs)
        else:
            final_reranked_docs = reranked_docs

        # Assign unique citation IDs to file and link citations
        # This assigns unique ID similarly to file_id/link_id but with an integer rather than UUID
        next_citation_id = 1
        citations = {}

        for doc in final_reranked_docs:
            if not hasattr(doc, 'metadata'):
                continue
            doc_id = doc.metadata.get('file_id') or doc.metadata.get('link_id')
            if doc_id not in citations:
                citations[doc_id] = next_citation_id
                next_citation_id += 1
            doc.metadata['citation_id'] = citations[doc_id]

        logger.debug(f"Citations: {citations}")
        logger.debug(f"Final reranked docs: {final_reranked_docs}")
        return PromptTemplateInput(data={"user_prompt": input.user_prompt.strip(), "reranked_docs": final_reranked_docs})

    def _combine_sibling_docs(self, reranked_docs: DocList[TextDoc], sibling_docs: Dict[str, DocList[TextDoc]]) -> List[SearchedDoc]:
        """
        Combines reranked documents with their sibling documents.
        Args:
            reranked_docs (List[str]): The list of reranked document texts.
            sibling_docs (List[SearchedDoc]): The list of sibling documents.
        Returns:
            List[SearchedDoc]: The combined list of reranked documents with their siblings.
        """
        all_combined_docs = []
        for doc in reranked_docs:
            combined_docs = [doc]
            doc_id = doc.metadata.get("id")
            if doc_id and doc_id in sibling_docs:
                siblings = sibling_docs[doc_id]
                combined_docs.extend(siblings)
                combined_docs = sorted(combined_docs, key=lambda x: int(x.metadata.get("start_index", 0)))
                # Combine all texts
                combined_text = " ".join(e.text for e in combined_docs)

                found = any(combined_text == d.text for d in all_combined_docs)
                if found:
                    continue

                # Final result
                combined_element = TextDoc(
                    text=combined_text,
                    metadata=doc.metadata.copy() # Copy metadata from the original document
                )
                all_combined_docs.append(combined_element)
            else:
                all_combined_docs.append(doc)
        return all_combined_docs

    async def _async_call_reranker(
        self,
        user_prompt: str,
        retrieved_docs: List[str],
    ) -> RerankScoreResponse:
        """
        Async calls the reranker service to rerank the retrieved documents based on the initial query.
        Args:
            user_prompt (str): The initial query string.
            retrieved_docs (List[str]): The list of retrieved documents.
        Returns:
            RerankScoreResponse: The response from the reranker service.
        Raises:
            Timeout: If the request to the reranking service times out.
            RequestException: If there is an issue with the request to the reranking service.
            Exception: For any other exceptions that occur during the request.
        """

        # Each model server expects a different request payload:
        # - vLLM: OpenAI-compatible /v1/score, {"model", "text_1", "text_2"}, wraps scores in {"data": [...]}
        # - nai:  Cohere-style /v1/rerank, {"model", "query", "documents": [{text}]}, returns {"results": [{index, relevance_score}]}
        if self._model_server == "vllm":
            data = {"model": self._model_name, "text_1": user_prompt, "text_2": retrieved_docs,
                    "truncate_prompt_tokens": TRUNCATE_TO_MODEL_WINDOW}
        else:
            data = {"model": self._model_name, "query": user_prompt, "documents": [{"text": doc} for doc in retrieved_docs]}

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self._service_endpoint,
                    data=json.dumps(data),
                    headers={"Content-Type": "application/json", **self._headers},
                    timeout=180
                ) as response:
                    response_data = await response.json(content_type=None)
                    response.raise_for_status()  # Raises a HTTPError if the response status is 4xx, 5xx
                    # NAI returns {"results": [{index, relevance_score}]}; normalise to [{index, score}].
                    if self._model_server == "nai":
                        return [{"index": item["index"], "score": item["relevance_score"]} for item in response_data.get("results", [])]
                    # vLLM wraps the scores in {"data": [{index, score}, ...]}
                    return response_data.get("data", [])

        except TimeoutError:
            error_message = f"Request to reranking service timed out. Check if the service is running and reachable at '{self._service_endpoint}'."
            logger.error(error_message)
            raise TimeoutError(error_message)
        except RequestException as e:
            error_code = e.response.status_code if e.response else 'No response'
            error_message = f"Failed to send request to reranking service. Unable to connect to '{self._service_endpoint}', status_code: {error_code}. Check if the service url is reachable."
            logger.error(error_message)
            raise RequestException(error_message)
        except ClientResponseError as e:
            logger.error(f"A ClientResponseError error occurred while sending a request to the reranking service: {e}")
            raise
        except Exception as e:
            logger.error(f"An error occurred while requesting to the reranking service: {e}")
            raise Exception(f"An error occurred while requesting to the reranking service: {e}")

    async def _score_with_titles(self, user_prompt: str, docs: List[TextDoc]) -> RerankScoreResponse:
        """Score the chunks and, in the same call, each distinct document title (see README)."""
        titles = [document_title(doc.metadata) for doc in docs]
        distinct_titles = list(dict.fromkeys(t for t in titles if t))
        scores = await self._async_call_reranker(user_prompt, [doc.text for doc in docs] + distinct_titles)

        n = len(docs)
        title_scores = {distinct_titles[item["index"] - n]: item["score"] for item in scores if item["index"] >= n}
        chunk_scores = [item for item in scores if item["index"] < n]
        best = {}
        for item in chunk_scores:
            i = item["index"]
            if not titles[i]:
                continue
            metadata = docs[i].metadata or {}
            # object_name is unique only within a bucket; a chunk without file information stands alone.
            file_key = (metadata.get("file_id"), metadata.get("bucket_name"), metadata.get("filename") or metadata.get("object_name"))
            if not any(file_key):
                file_key = (i,)
            if file_key not in best or item["score"] > best[file_key]["score"]:
                best[file_key] = item
        for item in best.values():
            item["score"] = max(item["score"], title_scores.get(titles[item["index"]], 0.0))
        return chunk_scores

    def _filter_top_n(self, top_n: int, data: RerankScoreResponse, score_threshold: float=None) -> RerankScoreResponse:
        """
        Filter and return the top N responses based on their scores.

        Args:
            top_n (int): The number of top responses to filter.
            data (List[Dict[str, float]]): The list of responses with their scores.

        Returns:
            List[Dict[str, float]]: The filtered list of top responses.

        """
        top_n_outputs = heapq.nlargest(top_n, data, key=lambda x: x["score"])
        if score_threshold is not None:
            out = [s for s in top_n_outputs if s["score"] > score_threshold]
            return out
        return top_n_outputs
