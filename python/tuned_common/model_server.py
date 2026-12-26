"""A vllm or llama-server process serving one model, under MemGuard.

The two backends differ only in the command that starts them; both answer /health
(200 once the model is loaded; llama-server answers 503 while loading) and the
OpenAI-compatible /v1/completions and /v1/chat/completions. The model is served as
SERVED_NAME, on 127.0.0.1 and a free port. llama serves the GGUF file the caller
found (GgufLocator); vllm serves the case's Hugging Face id.

The server runs in <cwd>: "/" by default, so a relative path in a case's args is
an error rather than something found by chance; llama.cpp passes its checkout, so
its cases can name models/templates/<file>.

<server> is what runs the backend: for vllm the venv's python (run as
`python -I -m vllm.entrypoints.cli.main serve`, so the installed wheel loads and
not a source tree), for llama the llama-server binary.
"""

from json import dumps, loads
from os import environ
from pathlib import Path
from socket import socket
from time import monotonic, sleep
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from tuned_common.mem_guard import MemGuard
from tuned_common.mem_guard_options import MemGuardOptions
from tuned_common.model_suite_case import ModelSuiteCase

BACKENDS = ("vllm", "llama")
SERVED_NAME = "m"


class ModelServer:
    """Starts a case's model with a backend, waits for it, sends requests, stops it."""

    def __init__(
        self,
        backend: str,
        server: Path,
        case: ModelSuiteCase,
        options: MemGuardOptions,
        log: Path,
        gguf: Optional[Path] = None,
        cwd: Path = Path("/"),
        meminfo: Path = Path("/proc/meminfo"),
    ) -> None:
        if backend not in BACKENDS:
            raise ValueError(f"backend {backend!r} is not one of {BACKENDS}")
        self.port = ModelServer.free_port()
        self.command = ModelServer.command(backend, server, case, self.port, gguf)
        self.guard = MemGuard(options, meminfo)
        env = {**environ, **case.env}
        self.proc = self.guard.start(self.command, log, env, cwd=str(cwd))

    @staticmethod
    def command(
        backend: str,
        server: Path,
        case: ModelSuiteCase,
        port: int,
        gguf: Optional[Path] = None,
    ) -> list[str]:
        """The command that serves <case> with <backend> on <port>; llama serves
        <gguf>, the file the case's model was found as."""
        where = ["--host", "127.0.0.1", "--port", str(port)]
        if backend == "vllm":
            if case.hf_repo or gguf is not None:
                raise ValueError(f"{case.name}: hf_repo and a GGUF are for llama")
            return [
                str(server),
                "-I",
                "-m",
                "vllm.entrypoints.cli.main",
                "serve",
                case.model,
                "--served-model-name",
                SERVED_NAME,
                *where,
                *case.args,
            ]
        if backend == "llama":
            if gguf is None:
                raise ValueError(f"{case.name}: no GGUF file for the llama backend")
            model = ["--model", str(gguf)]
            return [str(server), *model, "--alias", SERVED_NAME, *where, *case.args]
        raise ValueError(f"backend {backend!r} is not one of {BACKENDS}")

    @staticmethod
    def free_port() -> int:
        """A TCP port nothing listens on now."""
        with socket() as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    def wait_ready(self, timeout_s: float) -> bool:
        """True once /health answers 200; False if the server exits or time runs out."""
        deadline = monotonic() + timeout_s
        while monotonic() < deadline:
            if self.proc.poll() is not None:
                return False
            status, _ = self.request("/health", None, timeout_s=5)
            if status == 200:
                return True
            sleep(1)
        return False

    def request(
        self, path: str, body: Optional[dict[str, Any]], timeout_s: float = 600
    ) -> tuple[int, dict[str, Any]]:
        """POST <body> (GET if None) to <path>; the HTTP status (0 when there was no
        answer) and the JSON reply (empty when it is not JSON)."""
        data = None if body is None else dumps(body).encode()
        req = Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(req, timeout=timeout_s) as r:
                return int(r.status), ModelServer._json(r.read())
        except HTTPError as e:
            return int(e.code), ModelServer._json(e.read())
        except (URLError, OSError):
            return 0, {}

    @staticmethod
    def _json(raw: bytes) -> dict[str, Any]:
        """<raw> as a JSON object; empty when it is not one."""
        try:
            value = loads(raw or b"{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def stop(self, why: str) -> int:
        """Stop the server (a no-op when it has exited) and return the guard's rc."""
        if self.proc.poll() is None:
            self.guard.stop(why=why)
        return self.guard.wait()
