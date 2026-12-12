"""Start the services a comparison needs, as local processes on free ports.

A :class:`Stack` runs one mock LLM, one OTLP sink and one RAG service per
version. Both versions talk to the same mock LLM, so the "provider" is held
constant and only the application differs.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from ..config import REPO_ROOT


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class VersionSpec:
    """One version of the RAG service: environment overrides and source tree."""

    name: str
    env: dict[str, str] = field(default_factory=dict)
    src_dir: Path | None = None  # another checkout (e.g. the base branch); default: this repo

    @classmethod
    def from_regressions(cls, name: str, regressions: str = "", telemetry: str = "on",
                         **extra_env: str) -> "VersionSpec":
        env = {"PERFLAB_REGRESSIONS": regressions, "PERFLAB_TELEMETRY": telemetry}
        env.update({k: str(v) for k, v in extra_env.items()})
        return cls(name, env)


class Stack:
    def __init__(self, versions: list[VersionSpec], llm_env: dict[str, str] | None = None,
                 llm_base_url: str | None = None, log_dir: Path | None = None):
        self.versions = versions
        self.llm_env = llm_env or {}
        self.external_llm = llm_base_url
        self.log_dir = log_dir or Path(tempfile.mkdtemp(prefix="perflab-"))
        self.procs: list[subprocess.Popen] = []
        self.urls: dict[str, str] = {}
        self.llm_url = ""
        self.sink_url = ""

    def _spawn(self, name: str, module: str, port: int, env: dict[str, str],
               src_dir: Path | None = None) -> str:
        root = (src_dir or REPO_ROOT).resolve()
        full_env = {**os.environ, **env, "PYTHONPATH": str(root / "src")}
        log = open(self.log_dir / f"{name}.log", "w")
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", module, "--host", "127.0.0.1", "--port", str(port),
             "--log-level", "warning", "--no-access-log"],
            cwd=root, env=full_env, stdout=log, stderr=subprocess.STDOUT)
        self.procs.append(proc)
        return f"http://127.0.0.1:{port}"

    @staticmethod
    def _wait(url: str, proc: subprocess.Popen, name: str, timeout_s: float = 90) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"{name} exited with code {proc.returncode}")
            try:
                r = httpx.get(url + "/healthz", timeout=1)
                if r.status_code == 200 and r.json().get("ready", True):
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise TimeoutError(f"{name} did not become healthy at {url}")

    def __enter__(self) -> "Stack":
        try:
            pending = []
            if self.external_llm:
                self.llm_url = self.external_llm
            else:
                self.llm_url = self._spawn("mock-llm", "perflab.mock_llm:app", free_port(), self.llm_env)
                pending.append((self.llm_url, self.procs[-1], "mock-llm"))
            self.sink_url = self._spawn("otlp-sink", "perflab.otlp_sink:app", free_port(), {})
            pending.append((self.sink_url, self.procs[-1], "otlp-sink"))
            llm_api = self.llm_url if self.external_llm else self.llm_url + "/v1"
            for spec in self.versions:
                env = {"PERFLAB_VERSION": spec.name, "PERFLAB_LLM_BASE_URL": llm_api,
                       "PERFLAB_OTLP_ENDPOINT": self.sink_url, **spec.env}
                url = self._spawn(spec.name, "perflab.api:app", free_port(), env, spec.src_dir)
                self.urls[spec.name] = url
                pending.append((url, self.procs[-1], spec.name))
            for url, proc, name in pending:
                self._wait(url, proc, name)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc) -> None:
        for proc in self.procs:
            if proc.poll() is None:
                proc.terminate()
        for proc in self.procs:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.procs.clear()
