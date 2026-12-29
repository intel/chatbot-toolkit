#!/bin/python3
# Copyright (C) 2024-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import argparse
import asyncio
import csv
import json
import logging
import math
import multiprocessing
import os
import queue
import random
import signal
import sys
import threading
import time

import aiohttp

USERS_PER_PROCESS = 16
CONNECT_TIMEOUT_S = 10
READ_TIMEOUT_S = 180
RATE_LIMIT_SLEEP_S = 5
BACKOFF_BASE_S = 0.5
BACKOFF_MAX_S = 8.0
SPAWN_HEADROOM_S = 5.0
DRAIN_TIMEOUT_S = READ_TIMEOUT_S + 30

class QueryPool:
    def __init__(self, file_path, n_tokens, tokenizer):
        self.lock = threading.Lock()
        self.next = 0
        self.questions = []
        self.tokenizer = tokenizer
        if file_path:
            with open(file_path, "r") as f:
                self.questions = self.__fix_questions([line.strip() for line in f if line.strip()], n_tokens)
        else:
            self.questions = self.__fix_questions(["What is the total revenue of Intel in 2023?"], n_tokens)
        random.shuffle(self.questions)

    def __fix_questions(self, questions, n_tokens):
        if n_tokens == 0:
            return questions

        new_questions = []
        for question in questions:
            new_questions.append(self.__fix_tokens(question, n_tokens))
        return new_questions

    def __fix_tokens(self, question, n_tokens):
        text = question
        max_retries = 5

        for i in range(0, max_retries):
            input_ids = self.tokenizer.encode(text, add_special_tokens=False)
            current_length = len(input_ids)

            if current_length < n_tokens:
                pad_ids = self.tokenizer.encode("There is also something else which I wanted to ask, but I can't remind myself. Let me think. ",
                                                add_special_tokens=False)
                while len(input_ids) < n_tokens:
                    input_ids.extend(pad_ids)

            extended_ids = input_ids[:n_tokens]
            text = self.tokenizer.decode(extended_ids, clean_up_tokenization_spaces=True)

            if len(self.tokenizer.encode(text, add_special_tokens=False)) == n_tokens:
                break

        return text

    def get(self):
        with self.lock:
            question = self.questions[self.next % len(self.questions)]
            self.next += 1
            return question

def parse_args(argv=None):
    """Load-test options; argv defaults to the process arguments."""
    parser = argparse.ArgumentParser(description="Load testing tool.")
    parser.add_argument("-f", type=str, help="Question File Location")
    parser.add_argument("-s", type=str, default="https://inteltoolkits.ai/api/v1/chatqna", help="Server Address format")
    parser.add_argument("-c", type=int, default=32, help="Concurrency Number")
    parser.add_argument("-d", type=str, default="30m", help="Execute Duration, when to stop the test")
    parser.add_argument("-u", type=str, default="0s", help="Worker startup delay time")
    parser.add_argument("-m", type=str, default="nomic-ai/nomic-embed-text-v1", help="tokenizer model")
    parser.add_argument("-e", type=int, default=200, help="Failures allowed before quitting")
    parser.add_argument("-b", type=str, default="uat.txt", help="Path to file with UAT")
    parser.add_argument("-x", type=int, default=0, help="Fix length of input query to X tokens (0 means no fixing)")
    parser.add_argument("-w", type=int, default=1, help="Warmup request per thread to skip")
    parser.add_argument("-p", type=int, default=0, help="Number of processes to split the -c users across. Use it to override default settings (0 means use USERS_PER_PROCESS const)")
    parser.add_argument("--ramp", type=str, default="2s", help="Spread worker starts over this time, on top of -u")
    return parser.parse_args(argv)

def duration_to_seconds(duration_str):
    units = {"s": 1, "m": 60, "h": 3600}
    return float(duration_str[:-1]) * units[duration_str[-1]]

def read_bearers(path, users):
    with open(path) as f:
        lines = [line.strip() for line in f]
    return [lines[u] if u < len(lines) else "" for u in range(users)]

def backoff_s(consecutive_failures):
    return min(BACKOFF_BASE_S * 2 ** (consecutive_failures - 1), BACKOFF_MAX_S) * (0.5 + random.random())

def chunk_content(payload):
    """Text of one streamed chunk; None for chunks without a delta (e.g. a usage-only chunk)."""
    choices = payload.get("choices") or []
    if not choices:
        return None
    return (choices[0].get("delta") or {}).get("content")

async def call_chatqna(session, url, headers, body, proxy):
    """One request on its own connection: (code, answer, first_chunk, overall, err)."""
    chunks = []
    first_chunk = 0.0
    start = time.perf_counter()
    try:
        async with session.post(url, headers=headers, data=body, proxy=proxy) as response:
            if response.status != 200:
                await response.read()
                return response.status, "", 0.0, time.perf_counter() - start, None
            async for line in response.content:
                line = line.rstrip(b"\r\n")
                if line == b"data: [DONE]":
                    break
                if line.startswith(b"data: "):
                    content = chunk_content(json.loads(line[6:]))
                    if content is None:
                        continue
                    chunks.append(content)
                    if not first_chunk:
                        first_chunk = time.perf_counter() - start
            return 200, "".join(chunks), first_chunk, time.perf_counter() - start, None
    # Like the threaded client: any failure is a counted error, never a dead worker.
    except Exception as e:
        return 0, "", first_chunk, time.perf_counter() - start, f"{type(e).__name__}: {e}"

async def worker(wid, users, args, questions, bearer, results, stop, start_at, end_at, proxy):
    await asyncio.sleep(max(0.0, start_at - time.monotonic()))
    logging.info(f"[{wid}] worker started")
    headers = {"Content-Type": "application/json", "authorization": "Bearer " + bearer}
    timeout = aiohttp.ClientTimeout(sock_connect=CONNECT_TIMEOUT_S, sock_read=READ_TIMEOUT_S)
    # force_close: every request opens its own TCP and TLS connection, as an independent user would.
    connector = aiohttp.TCPConnector(force_close=True, ssl=False, limit=0)
    failures = 0
    index = wid
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        while not stop.is_set() and time.monotonic() < end_at:
            q = index % len(questions)
            index += users
            body = json.dumps({"text": questions[q]})
            code, answer, first_chunk, overall, err = await call_chatqna(session, args.s, headers, body, proxy)
            results.put((wid, q, code, answer, first_chunk, overall, err))
            if code == 429:
                logging.error(f"[{wid}] hitting ratelimiter, sleeping for {RATE_LIMIT_SLEEP_S} seconds")
                await asyncio.sleep(RATE_LIMIT_SLEEP_S)
            elif code != 200 or err:
                failures += 1
                await asyncio.sleep(backoff_s(failures))
            else:
                failures = 0

async def exit_with_parent(parent_pid):
    # A SIGKILLed parent can't stop us, so stop sending load once it is gone.
    while os.getppid() == parent_pid:
        await asyncio.sleep(1)
    os._exit(1)

def run_workers(wids, users, args, questions, bearers, results, stop, start_at, end_at, proxy, parent_pid):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    ramp = duration_to_seconds(args.ramp)
    delay = duration_to_seconds(args.u)

    async def run():
        watchdog = asyncio.ensure_future(exit_with_parent(parent_pid))
        await asyncio.gather(*(
            worker(w, users, args, questions, bearers[w], results, stop,
                   start_at + w * delay + ramp * w / users, end_at, proxy)
            for w in wids
        ))
        watchdog.cancel()

    asyncio.run(run())

def proxy_for(url):
    """The proxy requests would use for url, honouring no_proxy CIDR entries; None to go direct."""
    import requests.utils
    return requests.utils.select_proxy(url, requests.utils.get_environ_proxies(url))

class Collector:
    """Counts tokens and writes rows in the main process, off the request path."""

    def __init__(self, writer, tokenizer, question_lens, warmup_req):
        self.writer = writer
        self.tokenizer = tokenizer
        self.question_lens = question_lens
        self.warmup_req = warmup_req
        self.iterations = {}
        self.failures = 0

    def add(self, wid, q, code, answer, first_chunk, overall, err):
        if code == 429:
            return
        answer_len = len(self.tokenizer.encode(answer, add_special_tokens=False)) if answer else 0
        if code != 200 or err or answer_len == 1:
            self.failures += 1
            if err:
                logging.error(f"[{wid}] exception {err}")
            elif code != 200:
                logging.error(f"[{wid}] unexpected response code {code} after {overall}")
            else:
                logging.error(f"[{wid}] unexpected output {answer!r}")
            return
        iteration = self.iterations.get(wid, 0)
        self.iterations[wid] = iteration + 1
        if iteration >= self.warmup_req:
            self.writer.writerow([self.question_lens[q], answer_len, first_chunk, overall, None, code])

def run_benchmark(args, output_file=None):
    """Run one load test; return (error, output_file). In-process callers get their signal handlers back."""
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        return _run(args, output_file)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)

def _run(args, output_file):
    print(' \n'.join(f'{k}: {v}' for k, v in vars(args).items()))

    # Imported here so the spawned load processes, which re-import this module, skip it.
    from transformers import AutoTokenizer
    tokenizer = AutoTokenizer.from_pretrained(args.m)

    interrupted = threading.Event()
    signal.signal(signal.SIGINT, lambda s, f: interrupted.set())
    signal.signal(signal.SIGTERM, lambda s, f: interrupted.set())

    questions = list(QueryPool(args.f, args.x, tokenizer).questions)
    question_lens = [len(tokenizer.encode(q, add_special_tokens=False)) for q in questions]
    num_workers = args.c
    try:
        bearers = read_bearers(args.b, num_workers)
    except OSError as e:
        logging.error(f"cannot read the bearer file {args.b}: {e}")
        return 1, output_file
    missing = [w for w, bearer in enumerate(bearers) if not bearer]
    if missing:
        logging.error(f"{args.b} has a bearer for {num_workers - len(missing)} of {num_workers} workers "
                      f"(one per line, missing from line {missing[0] + 1}); generate at least -c tokens")
        return 1, output_file
    duration = duration_to_seconds(args.d)
    if output_file is None:
        output_file = f"./bench_{time.strftime('%m%d-%H%M')}_c-{num_workers}_d-{args.u}.result.csv"

    ctx = multiprocessing.get_context("spawn")
    results = ctx.Queue()
    stop = ctx.Event()
    processes = min(args.p, num_workers) if args.p > 0 else max(1, min(math.ceil(num_workers / USERS_PER_PROCESS), os.cpu_count() or 1))
    start_at = time.monotonic() + SPAWN_HEADROOM_S
    end_at = start_at + duration
    proxy = proxy_for(args.s)
    procs = [
        ctx.Process(target=run_workers, args=(list(range(p, num_workers, processes)), num_workers, args,
                                              questions, bearers, results, stop, start_at, end_at, proxy,
                                              os.getpid()), daemon=True)
        for p in range(processes)
    ]
    logging.info(f"{num_workers} workers in {processes} processes, proxy: {proxy or 'none'}")

    error = 0
    try:
        for proc in procs:
            proc.start()
        with open(output_file, "w", newline="") as csvfile:
            collector = Collector(csv.writer(csvfile), tokenizer, question_lens, args.w)
            while time.monotonic() < end_at and not interrupted.is_set():
                try:
                    collector.add(*results.get(timeout=0.5))
                    csvfile.flush()
                except queue.Empty:
                    pass
                if collector.failures > args.e:
                    print(f"allowed failures {collector.failures} exceeded, quitting")
                    error = 1
                    break
                dead = [p for p, proc in enumerate(procs) if proc.exitcode is not None]
                if dead:
                    logging.error(f"load process(es) {dead} exited early (exit codes "
                                  f"{[procs[p].exitcode for p in dead]}), quitting")
                    error = 1
                    break
            stop.set()
            while True:
                try:
                    collector.add(*results.get_nowait())
                except queue.Empty:
                    break
            # Like the threaded client, requests still in flight at the deadline are awaited but not recorded.
            drain_until = time.monotonic() + DRAIN_TIMEOUT_S
            while any(proc.is_alive() for proc in procs) and time.monotonic() < drain_until:
                try:
                    results.get(timeout=0.5)
                except queue.Empty:
                    pass
    finally:
        stop.set()
        for proc in procs:
            proc.join(timeout=5)
            if proc.is_alive():
                proc.terminate()
    return error, output_file

def main():
    args = parse_args()
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    error, _ = run_benchmark(args)
    sys.exit(error)

if __name__ == "__main__":
    main()
