#!/bin/python3
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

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

try:
    import orjson

    def _loads(raw: bytes):
        return orjson.loads(raw)
except ImportError:
    def _loads(raw: bytes):
        return json.loads(raw)

from tests.e2e.benchmarks.chatqna.benchmark import QueryPool, duration_to_seconds
from tests.e2e.benchmarks.chatqna.benchmark import parse_args as _base_parse_args

USERS_PER_PROCESS = 16
DEFAULT_RAMP_S = 2.0
CONNECT_TIMEOUT_S = 10
READ_TIMEOUT_S = 180
RATE_LIMIT_SLEEP_S = 5
BACKOFF_BASE_S = 0.5
BACKOFF_MAX_S = 8.0
DRAIN_TIMEOUT_S = READ_TIMEOUT_S + 30
SPAWN_HEADROOM_S = 5.0

logger = logging.getLogger(__name__)


def parse_args(argv=None):
    """benchmark.py's options, plus the process count, start ramp and CPU pinning."""
    extra, rest = [], []
    argv = list(sys.argv[1:] if argv is None else argv)
    while argv:
        arg = argv.pop(0)
        if arg in ("-p", "--ramp", "--cpus"):
            extra += [arg, argv.pop(0)]
        else:
            rest.append(arg)
    args = _base_parse_args(rest)
    args.p = 0
    args.ramp = f"{DEFAULT_RAMP_S}s"
    args.cpus = ""
    for flag, value in zip(extra[::2], extra[1::2]):
        setattr(args, {"-p": "p", "--ramp": "ramp", "--cpus": "cpus"}[flag], int(value) if flag == "-p" else value)
    return args


def parse_cpus(spec: str) -> set[int]:
    """CPU list like ``0-7,64-71`` as a set; empty means no pinning."""
    cpus: set[int] = set()
    for part in filter(None, (p.strip() for p in spec.split(","))):
        low, _, high = part.partition("-")
        cpus.update(range(int(low), int(high or low) + 1))
    return cpus


def process_count(users: int, requested: int = 0) -> int:
    if requested > 0:
        return min(requested, users)
    return max(1, min(math.ceil(users / USERS_PER_PROCESS), os.cpu_count() or 1))


def user_slices(users: int, processes: int) -> list[list[int]]:
    """Users dealt round-robin to processes, so every process starts users across the whole ramp."""
    return [list(range(p, users, processes)) for p in range(processes)]


def start_offset(user: int, users: int, ramp_s: float, delay_s: float) -> float:
    return user * delay_s + (ramp_s * user / users if users else 0.0)


def backoff_s(consecutive_failures: int, rng=random.random) -> float:
    return min(BACKOFF_BASE_S * 2 ** (consecutive_failures - 1), BACKOFF_MAX_S) * (0.5 + rng())


def parse_sse_line(line: bytes):
    """``(content, done)`` for one streamed line; ``content`` is None for non-data lines."""
    line = line.rstrip(b"\r\n")
    if line == b"data: [DONE]":
        return None, True
    if line.startswith(b"data: "):
        return _loads(line[6:])["choices"][0]["delta"]["content"], False
    return None, False


async def _request(session, url, headers, body):
    """One request on its own connection: ``(code, answer, first_chunk_s, overall_s, err)``."""
    import aiohttp

    chunks: list[str] = []
    first_chunk = 0.0
    start = time.perf_counter()
    try:
        async with session.post(url, headers=headers, data=body) as response:
            if response.status != 200:
                await response.read()
                return response.status, "", 0.0, time.perf_counter() - start, None
            async for line in response.content:
                content, done = parse_sse_line(line)
                if done:
                    break
                if content is not None:
                    if not first_chunk:
                        first_chunk = time.perf_counter() - start
                    chunks.append(content)
            return 200, "".join(chunks), first_chunk, time.perf_counter() - start, None
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, KeyError) as exc:
        return 0, "", first_chunk, time.perf_counter() - start, f"{type(exc).__name__}: {exc}"


async def _user(user, users, args, questions, bearer, results, stop, t0):
    import aiohttp

    await asyncio.sleep(max(0.0, t0 + start_offset(user, users, duration_to_seconds(args.ramp),
                                                    duration_to_seconds(args.u)) - time.monotonic()))
    headers = {"Content-Type": "application/json", "authorization": f"Bearer {bearer}"}
    timeout = aiohttp.ClientTimeout(sock_connect=CONNECT_TIMEOUT_S, sock_read=READ_TIMEOUT_S)
    # force_close: a new TCP+TLS connection per request, like an independent user's browser tab.
    connector = aiohttp.TCPConnector(force_close=True, ssl=False, limit=0)
    failures = 0
    index = user
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        while not stop.is_set():
            q = index % len(questions)
            index += users
            body = _dumps_question(questions[q])
            code, answer, first, overall, err = await _request(session, args.s, headers, body)
            results.put((user, q, code, answer, first, overall, err))
            if code == 429:
                await asyncio.sleep(RATE_LIMIT_SLEEP_S)
            elif code != 200 or err:
                failures += 1
                await asyncio.sleep(backoff_s(failures))
            else:
                failures = 0


def _dumps_question(question: str) -> bytes:
    return json.dumps({"text": question}).encode()


def _process_main(slice_, users, args, questions, bearers, results, stop, t0, cpus):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if cpus:
        os.sched_setaffinity(0, cpus)

    async def run():
        await asyncio.gather(*(
            _user(u, users, args, questions, bearers[u], results, stop, t0) for u in slice_
        ))

    asyncio.run(run())


def read_bearers(path: str, users: int) -> list[str]:
    with open(path) as handle:
        lines = [line.strip() for line in handle]
    return [lines[u] if u < len(lines) else "" for u in range(users)]


class Collector:
    """Tokenizes and writes rows in the parent, off the request path; applies warmup and failure counting."""

    def __init__(self, writer, tokenizer, question_lens, warmup):
        self.writer = writer
        self.tokenizer = tokenizer
        self.question_lens = question_lens
        self.warmup = warmup
        self.successes: dict[int, int] = {}
        self.failures = 0

    def add(self, user, q, code, answer, first, overall, err):
        if code == 429:
            return
        answer_len = len(self.tokenizer.encode(answer, add_special_tokens=False)) if answer else 0
        ok = code == 200 and not err and answer_len != 1
        if not ok:
            self.failures += 1
            reason = err or (f"HTTP {code}" if code != 200 else "unexpected output")
            logger.error("[%d] %s", user, reason)
            return
        done = self.successes.get(user, 0)
        self.successes[user] = done + 1
        if done >= self.warmup:
            self.writer.writerow([self.question_lens[q], answer_len, first, overall, None, code])


def run_benchmark(args, output_file=None):
    """Run one load test and return ``(error, output_file)``; drop-in for benchmark.run_benchmark."""
    print(" \n".join(f"{k}: {v}" for k, v in vars(args).items()))
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(args.m)
    questions = list(QueryPool(args.f, args.x, tokenizer).questions)
    question_lens = [len(tokenizer.encode(q, add_special_tokens=False)) for q in questions]
    users = args.c
    bearers = read_bearers(args.b, users)
    if not all(bearers):
        logger.error("%s has fewer than %d bearer tokens", args.b, users)
        return 1, output_file
    if output_file is None:
        output_file = f"./bench_{time.strftime('%m%d-%H%M')}_c-{users}_d-{args.u}.result.csv"

    ctx = multiprocessing.get_context("spawn")
    results = ctx.Queue()
    stop = ctx.Event()
    interrupted = threading.Event()
    previous = signal.signal(signal.SIGINT, lambda s, f: interrupted.set())
    processes = process_count(users, args.p)
    cpus = parse_cpus(args.cpus)
    duration = duration_to_seconds(args.d)
    t0 = time.monotonic() + SPAWN_HEADROOM_S
    workers = [
        ctx.Process(target=_process_main, args=(s, users, args, questions, bearers, results, stop, t0, cpus),
                    daemon=True)
        for s in user_slices(users, processes)
    ]
    logger.info("Load: %d users in %d processes, ramp %s", users, processes, args.ramp)
    error = 0
    try:
        for worker in workers:
            worker.start()
        with open(output_file, "w", newline="") as csvfile:
            collector = Collector(csv.writer(csvfile), tokenizer, question_lens, args.w)
            deadline = t0 + duration
            while time.monotonic() < deadline and not interrupted.is_set():
                try:
                    collector.add(*results.get(timeout=0.5))
                    csvfile.flush()
                except queue.Empty:
                    pass
                if collector.failures > args.e:
                    print(f"allowed failures {collector.failures} exceeded, quitting")
                    error = 1
                    break
            stop.set()
            drain_until = time.monotonic() + DRAIN_TIMEOUT_S
            while any(w.is_alive() for w in workers) and time.monotonic() < drain_until:
                try:
                    collector.add(*results.get(timeout=0.5))
                except queue.Empty:
                    pass
            while True:
                try:
                    collector.add(*results.get_nowait())
                except queue.Empty:
                    break
            csvfile.flush()
    finally:
        stop.set()
        for worker in workers:
            worker.join(timeout=5)
            if worker.is_alive():
                worker.terminate()
        signal.signal(signal.SIGINT, previous)
    return error, output_file


def main():
    args = parse_args()
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    error, _ = run_benchmark(args)
    sys.exit(error)


if __name__ == "__main__":
    main()
