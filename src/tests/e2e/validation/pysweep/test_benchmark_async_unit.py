# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import csv
import io

import allure
import pytest

from tests.e2e.benchmarks.chatqna import benchmark, benchmark_async as ba


@allure.feature("pysweep")
def test_parse_args_accepts_every_benchmark_py_option():
    argv = ["-f", "q.csv", "-c", "128", "-d", "5m", "-u", "0s", "-m", "org/tok", "-e", "200",
            "-b", "uat.txt", "-x", "128", "-w", "1"]
    args = ba.parse_args(argv)
    assert vars(benchmark.parse_args(argv)).items() <= vars(args).items()
    assert (args.p, args.ramp, args.cpus) == (0, f"{ba.DEFAULT_RAMP_S}s", "")


@allure.feature("pysweep")
def test_parse_args_takes_the_extra_options():
    args = ba.parse_args(["-c", "32", "-p", "4", "--ramp", "5s", "--cpus", "0-3"])
    assert (args.c, args.p, args.ramp, args.cpus) == (32, 4, "5s", "0-3")


@allure.feature("pysweep")
def test_parse_cpus_reads_ranges_and_singles():
    assert ba.parse_cpus("0-3,8,10-11") == {0, 1, 2, 3, 8, 10, 11}
    assert ba.parse_cpus("") == set()


@allure.feature("pysweep")
@pytest.mark.parametrize("users, requested, expected", [(1, 0, 1), (16, 0, 1), (17, 0, 2), (128, 0, 8), (4, 8, 4)])
def test_process_count_gives_each_process_at_most_16_users(users, requested, expected, monkeypatch):
    monkeypatch.setattr(ba.os, "cpu_count", lambda: 256)
    assert ba.process_count(users, requested) == expected


@allure.feature("pysweep")
def test_user_slices_cover_every_user_once():
    slices = ba.user_slices(10, 3)
    assert slices == [[0, 3, 6, 9], [1, 4, 7], [2, 5, 8]]
    assert sorted(u for s in slices for u in s) == list(range(10))


@allure.feature("pysweep")
def test_start_offsets_spread_users_over_the_ramp():
    offsets = [ba.start_offset(u, 4, ramp_s=2.0, delay_s=0.0) for u in range(4)]
    assert offsets == [0.0, 0.5, 1.0, 1.5]
    assert ba.start_offset(2, 4, ramp_s=0.0, delay_s=3.0) == 6.0


@allure.feature("pysweep")
def test_backoff_doubles_with_jitter_and_is_capped():
    assert ba.backoff_s(1, rng=lambda: 0.5) == ba.BACKOFF_BASE_S
    assert ba.backoff_s(3, rng=lambda: 0.5) == ba.BACKOFF_BASE_S * 4
    assert ba.backoff_s(20, rng=lambda: 1.0) == ba.BACKOFF_MAX_S * 1.5
    assert ba.backoff_s(1, rng=lambda: 0.0) == ba.BACKOFF_BASE_S * 0.5


@allure.feature("pysweep")
def test_parse_sse_line_returns_content_and_done():
    assert ba.parse_sse_line(b'data: {"choices": [{"delta": {"content": "Hi"}}]}\n') == ("Hi", False)
    assert ba.parse_sse_line(b"data: [DONE]\r\n") == (None, True)
    assert ba.parse_sse_line(b"\n") == (None, False)


class _Tokenizer:
    def encode(self, text, add_special_tokens=False):
        return text.split()


def _collector(warmup=0):
    out = io.StringIO()
    return ba.Collector(csv.writer(out), _Tokenizer(), question_lens=[3, 5], warmup=warmup), out


@allure.feature("pysweep")
def test_collector_writes_benchmark_py_columns():
    collector, out = _collector()
    collector.add(0, 1, 200, "one two three", 0.4, 2.5, None)
    assert list(csv.reader(io.StringIO(out.getvalue()))) == [["5", "3", "0.4", "2.5", "", "200"]]


@allure.feature("pysweep")
def test_collector_skips_each_users_warmup_successes():
    collector, out = _collector(warmup=1)
    for user in (0, 0, 1):
        collector.add(user, 0, 200, "a b", 0.1, 1.0, None)
    assert len(out.getvalue().splitlines()) == 1


@allure.feature("pysweep")
def test_collector_counts_errors_bad_codes_and_one_token_answers_as_failures():
    collector, out = _collector()
    collector.add(0, 0, 0, "", 0.0, 10.0, "ClientConnectorError: boom")
    collector.add(0, 0, 503, "", 0.0, 0.1, None)
    collector.add(0, 0, 200, "single", 0.1, 0.2, None)
    assert (collector.failures, out.getvalue()) == (3, "")


@allure.feature("pysweep")
def test_collector_ignores_rate_limited_requests():
    collector, out = _collector()
    collector.add(0, 0, 429, "", 0.0, 0.1, None)
    assert (collector.failures, out.getvalue()) == (0, "")


@allure.feature("pysweep")
def test_read_bearers_gives_one_token_per_user(tmp_path):
    path = tmp_path / "uat.txt"
    path.write_text("t0\nt1\n")
    assert ba.read_bearers(str(path), 3) == ["t0", "t1", ""]
