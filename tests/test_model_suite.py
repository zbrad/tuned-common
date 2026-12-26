"""Tests for the models suite: ModelSuite, ModelServer, ModelSuiteCase and
ModelSuitePrompt.

The end-to-end tests serve a stand-in: a small script that takes llama-server's flags
(--port, --alias, --model) and answers /health and the two OpenAI-compatible paths,
"Paris" for a prompt about France and "56" for 7 times 8. The memory floor comes
from a fake meminfo.
"""

from os import replace
from pathlib import Path
from sys import executable

from pytest import raises

from tuned_common.mem_guard_options import GIB_KIB, MemGuardOptions
from tuned_common.model_server import SERVED_NAME, ModelServer
from tuned_common.model_suite import MISUSE_RC, ModelSuite
from tuned_common.model_suite_case import ModelSuiteCase
from tuned_common.model_suite_prompt import ModelSuitePrompt

ROOT = Path(__file__).resolve().parent.parent
FLOOR = 16 * GIB_KIB

STAND_IN = """#!{python}
from http.server import BaseHTTPRequestHandler, HTTPServer
from json import dumps, loads
from sys import argv
from time import sleep

port = int(argv[argv.index("--port") + 1])
if "--never-ready" in argv:
    sleep(3600)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, body):
        data = dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(200 if self.path == "/health" else 404, {{}})

    def do_POST(self):
        body = loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = body.get("prompt") or body["messages"][0]["content"]
        answer = " no idea"
        if "France" in text:
            answer = " Paris."
        elif "7 times 8" in text:
            answer = " 56"
        usage = {{"completion_tokens": 3}}
        if self.path == "/v1/completions":
            self.reply(200, {{"choices": [{{"text": answer}}], "usage": usage}})
        else:
            msg = {{"role": "assistant", "content": answer}}
            self.reply(200, {{"choices": [{{"message": msg}}], "usage": usage}})


HTTPServer(("127.0.0.1", port), H).serve_forever()
"""

CASE = """tier = "{tier}"
model = "~/models/stand-in.gguf"
args = {args}
timeout_s = {timeout}

[[prompts]]
kind = "completion"
text = "The capital of France is"
expect = ["paris"]

[[prompts]]
kind = "chat"
text = "What is 7 times 8?"
expect = ["{chat_expect}"]
"""


def _meminfo(path: Path, avail_gib: float) -> Path:
    """Write <path> in one step, as /proc/meminfo reads."""
    tmp = path.with_suffix(".tmp")
    avail = int(avail_gib * GIB_KIB)
    tmp.write_text(f"MemTotal: 125000000 kB\nMemAvailable: {avail} kB\n")
    replace(tmp, path)
    return path


def _server(tmp_path: Path) -> Path:
    """The stand-in llama-server script."""
    path = tmp_path / "llama-server"
    path.write_text(STAND_IN.format(python=executable))
    path.chmod(0o755)
    return path


def _case(
    directory: Path,
    name: str,
    tier: str = "small",
    chat_expect: str = "56",
    args: str = "[]",
    timeout: int = 60,
) -> Path:
    """Write case <name> into <directory>."""
    directory.mkdir(exist_ok=True)
    path = directory / f"{name}.toml"
    path.write_text(
        CASE.format(tier=tier, chat_expect=chat_expect, args=args, timeout=timeout)
    )
    return path


def _suite(
    tmp_path: Path, cases: list[ModelSuiteCase], avail_gib: float = 64
) -> ModelSuite:
    """A llama-backend suite on the stand-in, with a fake meminfo."""
    return ModelSuite(
        "llama",
        _server(tmp_path),
        FLOOR,
        cases,
        tmp_path / "results.log",
        tmp_path / "logs",
        _meminfo(tmp_path / "meminfo", avail_gib),
    )


def test_suite_passes_when_every_answer_matches(tmp_path: Path) -> None:
    case = ModelSuiteCase.load(_case(tmp_path / "cases", "good"))
    assert _suite(tmp_path, [case]).run() == 0
    text = (tmp_path / "results.log").read_text()
    assert "=== Model suite summary: passed (1 cases) ===" in text
    assert "ok:   prompt 1 (completion, HTTP 200" in text
    assert "ok:   prompt 2 (chat, HTTP 200" in text
    assert "6 tokens" in text and "tok/s" in text


def test_suite_fails_on_a_wrong_answer_and_names_the_case(tmp_path: Path) -> None:
    good = ModelSuiteCase.load(_case(tmp_path / "cases", "good"))
    bad = ModelSuiteCase.load(_case(tmp_path / "cases", "bad", chat_expect="57"))
    assert _suite(tmp_path, [good, bad]).run() == 1
    text = (tmp_path / "results.log").read_text()
    assert "=== Model suite summary: FAILED (1 of 2 cases: bad) ===" in text
    assert "FAIL: prompt 2 (chat" in text


def test_suite_fails_a_server_that_is_never_ready(tmp_path: Path) -> None:
    case = ModelSuiteCase.load(
        _case(tmp_path / "cases", "slow", args='["--never-ready"]', timeout=3)
    )
    assert _suite(tmp_path, [case]).run() == 1
    text = (tmp_path / "results.log").read_text()
    assert "FAIL: not ready: the case timeout passed" in text


def test_suite_fails_a_case_stopped_at_the_memory_floor(tmp_path: Path) -> None:
    case = ModelSuiteCase.load(_case(tmp_path / "cases", "big"))
    assert _suite(tmp_path, [case], avail_gib=8).run() == 1
    text = (tmp_path / "results.log").read_text()
    assert "stopped at the MemAvailable floor" in text


def test_command_vllm_serves_the_hf_id_from_the_venv_python(tmp_path: Path) -> None:
    case = ModelSuiteCase.load(
        _case(tmp_path / "cases", "v", args='["--max-model-len", "512"]')
    )
    command = ModelServer.command("vllm", Path("/venv/bin/python"), case, 8000)
    python = "/venv/bin/python"
    head = [python, "-I", "-m", "vllm.entrypoints.cli.main", "serve", case.model]
    assert command[:6] == head
    assert command[6:8] == ["--served-model-name", SERVED_NAME]
    assert command[-6:-2] == ["--host", "127.0.0.1", "--port", "8000"]
    assert command[-2:] == ["--max-model-len", "512"]


def test_command_llama_expands_the_path_or_uses_the_hf_repo(tmp_path: Path) -> None:
    path_case = ModelSuiteCase.load(_case(tmp_path / "cases", "p"))
    command = ModelServer.command("llama", Path("/bin/llama-server"), path_case, 9)
    assert command[1] == "--model" and not command[2].startswith("~")
    hf = ModelSuiteCase("h", "small", "org/repo", path_case.prompts, hf_file="x.gguf")
    command = ModelServer.command("llama", Path("/bin/llama-server"), hf, 9)
    assert command[1:5] == ["--hf-repo", "org/repo", "--hf-file", "x.gguf"]
    with raises(ValueError, match="hf_file is for the llama backend"):
        ModelServer.command("vllm", Path("/venv/bin/python"), hf, 9)


def test_load_dir_orders_by_tier_and_within_selects(tmp_path: Path) -> None:
    d = tmp_path / "cases"
    _case(d, "a-large", tier="large")
    _case(d, "b-small", tier="small")
    _case(d, "c-medium", tier="medium")
    cases = ModelSuiteCase.load_dir(d)
    assert [c.name for c in cases] == ["b-small", "c-medium", "a-large"]
    assert [c.name for c in cases if c.within("medium")] == ["b-small", "c-medium"]
    with raises(ValueError, match="tier 'huge'"):
        cases[0].within("huge")


def test_load_rejects_bad_case_files(tmp_path: Path) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text('tier = "small"\nmodel = "m"\n')
    with raises(ValueError, match="bad.toml: bad: no \\[\\[prompts\\]\\]"):
        ModelSuiteCase.load(bad)
    prompt = '[[prompts]]\nkind="chat"\ntext="t"\nexpect="x"\n'
    bad.write_text('tier = "tiny"\nmodel = "m"\n' + prompt)
    with raises(ValueError, match="tier 'tiny'"):
        ModelSuiteCase.load(bad)
    bad.write_text('tier = "small"\nmodel = "m"\nmodle = 1\n')
    with raises(ValueError, match="unknown keys \\['modle'\\]"):
        ModelSuiteCase.load(bad)
    bad.write_text('tier = "small"\nmodel = "m"\n[[prompts]]\nkind="chat"\ntext="t"\n')
    with raises(ValueError, match="expects nothing"):
        ModelSuiteCase.load(bad)
    with raises(ValueError, match="no \\*.toml cases"):
        ModelSuiteCase.load_dir(tmp_path / "empty")


def test_prompt_body_and_reply_text_for_both_kinds() -> None:
    kwargs = {"chat_template_kwargs": {"enable_thinking": False}}
    chat = ModelSuitePrompt("chat", "hi", ("x",), 8, kwargs)
    assert chat.path() == "/v1/chat/completions"
    assert chat.body("m") == {
        "model": "m",
        "max_tokens": 8,
        "temperature": 0,
        "messages": [{"role": "user", "content": "hi"}],
        **kwargs,
    }
    done = ModelSuitePrompt("completion", "hi", ("Paris",))
    assert done.body("m")["prompt"] == "hi" and done.path() == "/v1/completions"
    reply = {"choices": [{"message": {"content": "a"}}]}
    assert ModelSuitePrompt.reply_text("chat", reply) == "a"
    assert ModelSuitePrompt.reply_text("completion", {}) == ""
    assert done.passes(" PARIS, of course") and not done.passes("Lyon")


def test_main_misuse_is_64(tmp_path: Path) -> None:
    assert ModelSuite.main([]) == MISUSE_RC
    server = _server(tmp_path)
    d = tmp_path / "cases"
    _case(d, "only")
    common = [
        "--backend", "llama", "--server", str(server), "--variant", "gb10",
        "--cases", str(d), "--results", str(tmp_path / "r.log"),
        "--log-dir", str(tmp_path / "logs"), "--data-dir", str(ROOT),
    ]
    assert ModelSuite.main([*common, "--tier", "huge"]) == MISUSE_RC
    assert ModelSuite.main([*common, "--tier", "small", "--case", "nope"]) == MISUSE_RC
    bad_variant = [*common, "--tier", "small", "--variant", "nope"]
    assert ModelSuite.main(bad_variant) == MISUSE_RC


def test_variant_floor_is_the_device_files(tmp_path: Path) -> None:
    assert MemGuardOptions.variant_floor_kib("gb10", ROOT) == FLOOR
