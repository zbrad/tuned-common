"""The models suite: serve each case's model (vllm or llama-server), check its answers.

Each case (ModelSuiteCase, a TOML file in the repo's tuned/model_suite/) is served by
ModelServer under MemGuard: stopped below the variant's GPU_TUNED_MEM_FLOOR_GIB or
after the case's timeout. Once /health answers, each prompt is sent greedy; the case
passes when every reply contains one of its expected strings. Load time and tokens/s
are recorded, not gated. Cases run one at a time, smallest tier first.

    python3 -I tuned/common-py/tuned_common/model_suite.py \\
        --backend vllm|llama --server PATH --variant gb10 \\
        --cases tuned/model_suite --tier small|medium|large \\
        --results FILE --log-dir DIR [--case NAME ...] [--data-dir DIR] \\
        [--model-path DIR ...] [--cwd DIR] [--header LINE ...]

--tier runs that tier and the smaller ones; --case (repeatable) narrows to named cases.
--server is the venv's python for vllm, the llama-server binary for llama. A llama
case's GGUF is found by GgufLocator in its hf_repo's hub cache, then the --model-path
directories (repeatable, in order); one not found fails its case. The server runs
in --cwd (default /). --header lines (repeatable) go after the results file's first
line, for what the caller tested (a tarball, a wheel); a "cases:" line names every
case run. Each server's output goes to <log-dir>/<case>.log. The results file ends
with a "=== Model suite summary: ... ===" line, as the other test logs do.

Exit code: 0 when every case passed, 1 when one failed, 64 on misuse.
"""

from argparse import ArgumentParser
from datetime import datetime, timezone
from logging import INFO, basicConfig, getLogger
from pathlib import Path
from sys import argv
from sys import exit as sys_exit
from sys import path as sys_path
from time import monotonic
from typing import IO, Any, Optional

if not __package__:  # run as a script: make the tuned_common package importable
    sys_path.insert(0, str(Path(__file__).resolve().parent.parent))

from tuned_common.gguf_locator import GgufLocator  # noqa: E402
from tuned_common.mem_guard import FLOOR_RC, TIMEOUT_RC  # noqa: E402
from tuned_common.mem_guard_options import GIB_KIB, MemGuardOptions  # noqa: E402
from tuned_common.model_server import BACKENDS, SERVED_NAME, ModelServer  # noqa: E402
from tuned_common.model_suite_case import TIERS, ModelSuiteCase  # noqa: E402
from tuned_common.model_suite_prompt import ModelSuitePrompt  # noqa: E402

logger = getLogger(__name__)

MISUSE_RC = 64
GRACE_S = 60.0


class ModelSuite:
    """Runs cases with one backend and writes the results log."""

    def __init__(
        self,
        backend: str,
        server: Path,
        floor_kib: int,
        cases: list[ModelSuiteCase],
        results: Path,
        log_dir: Path,
        locator: Optional[GgufLocator] = None,
        cwd: Path = Path("/"),
        meminfo: Path = Path("/proc/meminfo"),
        header: tuple[str, ...] = (),
    ) -> None:
        if backend not in BACKENDS:
            raise ValueError(f"backend {backend!r} is not one of {BACKENDS}")
        if not cases:
            raise ValueError("no cases to run")
        self.backend = backend
        self.server = server
        self.floor_kib = floor_kib
        self.cases = cases
        self.results = results
        self.log_dir = log_dir
        self.locator = locator if locator is not None else GgufLocator([])
        self.cwd = cwd
        self.meminfo = meminfo
        self.header = header
        self._out: Optional[IO[str]] = None

    def run(self) -> int:
        """Run every case; 0 when all passed, else 1."""
        self.log_dir.mkdir(parents=True, exist_ok=True)
        failed: list[str] = []
        with open(self.results, "w") as out:
            self._out = out
            self._line(f"models suite: backend {self.backend}, server {self.server}")
            for line in self.header:
                self._line(line)
            names = ", ".join(c.name for c in self.cases)
            self._line(f"cases: {len(self.cases)} ({names})")
            self._line(f"started: {ModelSuite._now()}")
            for case in self.cases:
                if not self.run_case(case):
                    failed.append(case.name)
            self._line(f"finished: {ModelSuite._now()}")
            n = len(self.cases)
            if failed:
                self._line(
                    f"=== Model suite summary: FAILED ({len(failed)} of {n} cases: "
                    f"{', '.join(failed)}) ==="
                )
            else:
                self._line(f"=== Model suite summary: passed ({n} cases) ===")
            self._out = None
        return 1 if failed else 0

    def run_case(self, case: ModelSuiteCase) -> bool:
        """Serve <case>, send its prompts, stop it; True when every prompt passed."""
        self._line("")
        self._line(f"== {case.name} ({case.tier}): {case.model}")
        options = MemGuardOptions(
            self.floor_kib, timeout_s=case.timeout_s, grace_s=GRACE_S
        )
        log = self.log_dir / f"{case.name}.log"
        gguf: Optional[Path] = None
        if self.backend == "llama":
            gguf, tried = self.locator.find(case.model, case.hf_repo)
            if gguf is None:
                self._line(f"  FAIL: {case.model} not found; tried {', '.join(tried)}")
                return False
            self._line(f"  model file: {gguf}")
        start = monotonic()
        srv = ModelServer(
            self.backend,
            self.server,
            case,
            options,
            log,
            gguf,
            self.cwd,
            self.meminfo,
        )
        self._line(f"  command: {' '.join(srv.command)}")
        if not srv.wait_ready(case.timeout_s):
            rc = srv.stop("the server is not ready")
            self._line(f"  FAIL: not ready: {ModelSuite._why(srv, rc)}; log {log}")
            return False
        load_s = monotonic() - start
        ok = True
        tokens = 0
        gen_s = 0.0
        for i, prompt in enumerate(case.prompts, 1):
            passed, n, took = self.send(srv, i, prompt)
            ok = ok and passed
            tokens += n
            gen_s += took
        rc = srv.stop("the case is done")
        if srv.guard.stopped_rc in (FLOOR_RC, TIMEOUT_RC):
            self._line(f"  FAIL: {ModelSuite._why(srv, rc)}")
            ok = False
        low = (srv.guard.min_avail_kib or 0) / GIB_KIB
        rate = f"{tokens / gen_s:.1f} tok/s" if gen_s > 0 and tokens else "no tok/s"
        self._line(
            f"  ready in {load_s:.1f} s; {tokens} tokens, {rate}; "
            f"lowest MemAvailable {low:.1f} GiB"
        )
        self._line(f"  {'ok' if ok else 'FAIL'}: {case.name}")
        return ok

    def send(
        self, srv: ModelServer, i: int, prompt: ModelSuitePrompt
    ) -> tuple[bool, int, float]:
        """Send prompt <i>; (passed, completion tokens, seconds), and log the result."""
        start = monotonic()
        status, reply = srv.request(prompt.path(), prompt.body(SERVED_NAME))
        took = monotonic() - start
        text = ModelSuitePrompt.reply_text(prompt.kind, reply)
        usage = reply.get("usage") or {}
        n = int(usage.get("completion_tokens") or 0)
        passed = status == 200 and prompt.passes(text)
        if status != 200 and not text:
            text = ModelSuite.error_text(reply)
        shown = " ".join(text.split())[:160]
        word = "ok:  " if passed else "FAIL:"
        self._line(
            f"  {word} prompt {i} ({prompt.kind}, HTTP {status}, {took:.1f} s): "
            f"expected one of {list(prompt.expect)}, got {shown!r}"
        )
        return passed, n, took

    @staticmethod
    def error_text(reply: dict[str, Any]) -> str:
        """The message of an error reply (OpenAI's {"error": {"message": ...}} or a bare
        "message" or "detail"); empty when it has none."""
        error = reply.get("error")
        if isinstance(error, dict) and error.get("message"):
            return f"error: {error['message']}"
        for key in ("message", "detail"):
            if reply.get(key):
                return f"error: {reply[key]}"
        return ""

    @staticmethod
    def _why(srv: ModelServer, rc: int) -> str:
        """Why the server stopped: the guard's reason, or its exit status."""
        if srv.guard.stopped_rc == FLOOR_RC:
            return "stopped at the MemAvailable floor"
        if srv.guard.stopped_rc == TIMEOUT_RC:
            return "the case timeout passed"
        return f"the server exited (rc {rc})"

    def _line(self, text: str) -> None:
        """A line in the results file, also logged."""
        logger.info("%s", text)
        if self._out is not None:
            self._out.write(text + "\n")
            self._out.flush()

    @staticmethod
    def _now() -> str:
        """The UTC time, ISO 8601 to the second."""
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def parser() -> ArgumentParser:
        """The command-line options; see the module docstring."""
        p = ArgumentParser(prog="model_suite.py", description="Run the models suite.")
        p.add_argument("--backend", required=True, choices=BACKENDS)
        p.add_argument("--server", required=True, type=Path)
        p.add_argument("--variant", required=True)
        p.add_argument("--cases", required=True, type=Path)
        p.add_argument("--tier", required=True, choices=TIERS)
        p.add_argument("--results", required=True, type=Path)
        p.add_argument("--log-dir", required=True, type=Path)
        p.add_argument("--case", action="append", default=[], dest="names")
        p.add_argument("--data-dir", type=Path)
        p.add_argument("--model-path", action="append", default=[], type=Path)
        p.add_argument("--cwd", type=Path, default=Path("/"))
        p.add_argument("--header", action="append", default=[])
        return p

    @staticmethod
    def main(args: list[str]) -> int:
        """The command-line entry point; misuse is rc 64."""
        basicConfig(level=INFO, format="%(message)s")
        try:
            opts = ModelSuite.parser().parse_args(args)
        except SystemExit:
            return MISUSE_RC
        try:
            # Absolute, since each server runs in --cwd; absolute(), not resolve():
            # a venv's python is a symlink, and resolving it would leave the venv.
            opts.server = opts.server.absolute()
            opts.cwd = opts.cwd.absolute()
            opts.model_path = [d.absolute() for d in opts.model_path]
            if not opts.server.is_file():
                raise ValueError(f"--server {opts.server} is not a file")
            floor = MemGuardOptions.variant_floor_kib(opts.variant, opts.data_dir)
            cases = [
                c for c in ModelSuiteCase.load_dir(opts.cases) if c.within(opts.tier)
            ]
            if opts.names:
                missing = set(opts.names) - {c.name for c in cases}
                if missing:
                    raise ValueError(
                        f"no case {sorted(missing)} in {opts.cases} at tier {opts.tier}"
                    )
                cases = [c for c in cases if c.name in opts.names]
            suite = ModelSuite(
                opts.backend,
                opts.server,
                floor,
                cases,
                opts.results,
                opts.log_dir,
                GgufLocator(opts.model_path),
                opts.cwd,
                header=tuple(opts.header),
            )
        except ValueError as e:
            logger.error("model_suite: %s", e)
            return MISUSE_RC
        return suite.run()


if __name__ == "__main__":
    sys_exit(ModelSuite.main(argv[1:]))
