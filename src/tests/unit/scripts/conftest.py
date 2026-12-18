#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import subprocess
import sys

import pytest


@pytest.fixture
def run_play(tmp_path):
    """Runs a localhost play that writes its result as JSON to out_file, and returns it."""

    def run(play, extra_vars, env=None):
        out = tmp_path / "out.json"
        (tmp_path / "play.yaml").write_text(play)
        (tmp_path / "vars.json").write_text(json.dumps({**extra_vars, "out_file": str(out)}))
        proc = subprocess.run(
            [sys.executable, "-m", "ansible", "playbook", "-i", "localhost,", "-c", "local",
             "-e", f"@{tmp_path / 'vars.json'}", str(tmp_path / "play.yaml")],
            env={"ANSIBLE_NOCOLOR": "1", "PATH": "/usr/bin:/bin", "HOME": str(tmp_path), **(env or {})},
            capture_output=True, text=True, check=False,
        )
        return proc, json.loads(out.read_text()) if out.exists() else None

    return run
