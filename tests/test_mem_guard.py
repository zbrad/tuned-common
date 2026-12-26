"""Tests for tuned_common.mem_guard.MemGuard and MemGuardOptions, on a fake meminfo."""

from logging import ERROR, INFO
from os import kill, replace
from pathlib import Path
from signal import SIGTERM
from subprocess import PIPE, Popen
from sys import executable
from time import monotonic, sleep

from pytest import LogCaptureFixture, raises

from tuned_common.mem_guard import FLOOR_RC, TIMEOUT_RC, MemGuard
from tuned_common.mem_guard_options import GIB_KIB, MemGuardOptions

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "python" / "tuned_common" / "mem_guard.py"
FLOOR = 16 * GIB_KIB


def _meminfo(path: Path, avail_gib: float) -> Path:
    """Write <path> in one step, as /proc/meminfo reads: never seen half-written."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(f"MemTotal: 125000000 kB\nMemAvailable: {int(avail_gib * GIB_KIB)} kB\n")
    replace(tmp, path)
    return path


def _alive(pid: int) -> bool:
    """True while <pid> runs; a zombie (killed, not yet reaped) is not alive."""
    try:
        kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def _gone(pid: int) -> bool:
    """True once <pid> is dead, waiting up to 2 s for the SIGKILL to land."""
    deadline = monotonic() + 2
    while _alive(pid):
        if monotonic() > deadline:
            return False
        sleep(0.02)
    return True


def _wait_for(path: Path) -> None:
    deadline = monotonic() + 10
    while not (path.exists() and path.read_text().strip()):
        assert monotonic() < deadline, f"{path} never appeared"
        sleep(0.05)


def test_run_passes_the_command_rc_through(tmp_path: Path) -> None:
    """Plenty of memory: the command's own rc, and its output in the log."""
    guard = MemGuard(MemGuardOptions(FLOOR, interval_s=0.05), _meminfo(tmp_path / "mi", 100))
    log = tmp_path / "out.log"
    assert guard.run(["sh", "-c", "echo hello; exit 3"], log) == 3
    assert log.read_text() == "hello\n"
    assert guard.min_avail_kib == 100 * GIB_KIB


def test_run_below_floor_stops_the_whole_group(tmp_path: Path) -> None:
    """A low reading stops the command and the child it left in the background."""
    mi = _meminfo(tmp_path / "mi", 100)
    pidfile = tmp_path / "child.pid"
    mem_log = tmp_path / "mem"
    guard = MemGuard(MemGuardOptions(FLOOR, interval_s=0.05, grace_s=1, mem_log=mem_log), mi)
    guard.start(["sh", "-c", f"sleep 60 & echo $! > {pidfile}; wait"])
    _wait_for(pidfile)
    child = int(pidfile.read_text())
    _meminfo(mi, 15.5)
    started = monotonic()
    assert guard.wait() == FLOOR_RC
    assert monotonic() - started < 5
    assert _gone(child)
    assert "MemAvailable 15.5 GiB < 16.0 GiB floor" in mem_log.read_text()


def test_run_timeout_returns_timeout_rc(tmp_path: Path) -> None:
    """The wall-clock limit stops a command that would run on."""
    mi = _meminfo(tmp_path / "mi", 100)
    guard = MemGuard(MemGuardOptions(FLOOR, interval_s=0.05, timeout_s=0.3, grace_s=1), mi)
    started = monotonic()
    assert guard.run(["sleep", "60"]) == TIMEOUT_RC
    assert monotonic() - started < 5


def test_stop_escalates_to_sigkill_after_grace(tmp_path: Path) -> None:
    """A command that ignores SIGTERM is killed once the grace period ends."""
    mi = _meminfo(tmp_path / "mi", 100)
    guard = MemGuard(MemGuardOptions(FLOOR, interval_s=0.05, grace_s=0.3), mi)
    ready = tmp_path / "ready"
    guard.start(["sh", "-c", f"trap '' TERM; echo x > {ready}; while :; do sleep 0.1; done"])
    _wait_for(ready)
    guard.stop()
    assert guard.wait() == 128 + SIGTERM


def test_signal_ends_the_command_rc_is_128_plus_n(tmp_path: Path) -> None:
    """A command killed by a signal it did not get from the guard reports 128+N."""
    guard = MemGuard(MemGuardOptions(FLOOR, interval_s=0.05), _meminfo(tmp_path / "mi", 100))
    assert guard.run(["sh", "-c", "kill -TERM $$"]) == 128 + SIGTERM


def test_variant_floor_comes_from_the_device_file() -> None:
    """GB10 reserves more than a discrete-GPU variant; an unknown variant fails."""
    assert MemGuardOptions.variant_floor_kib("gb10", ROOT) == 16 * GIB_KIB
    assert MemGuardOptions.variant_floor_kib("rtx50", ROOT) < 16 * GIB_KIB
    assert MemGuardOptions.default_data_dir() == ROOT
    with raises(ValueError):
        MemGuardOptions.variant_floor_kib("rtx99", ROOT)


def test_cli_needs_a_floor_and_forwards_sigterm(tmp_path: Path) -> None:
    """The script: no floor, no "--" or an unknown variant is 64; SIGTERM stops the group."""
    for args in (["--", "true"], ["--variant", "gb10", "true"], ["--variant", "rtx99", "--", "true"]):
        assert Popen([executable, "-I", str(MODULE), *args], stderr=PIPE).wait() == 64
    ready = tmp_path / "ready"
    guard = Popen([executable, "-I", str(MODULE), "--variant", "gb10", "--grace", "1",
                   "--", "sh", "-c", f"echo x > {ready}; sleep 60"], stderr=PIPE)
    _wait_for(ready)
    guard.send_signal(SIGTERM)
    assert guard.wait(timeout=10) == 128 + SIGTERM


def test_bad_arguments_are_programming_errors(tmp_path: Path) -> None:
    """Misuse raises ValueError; a meminfo with no MemAvailable line too."""
    with raises(ValueError):
        MemGuardOptions(FLOOR, interval_s=0)
    with raises(ValueError):
        MemGuardOptions(FLOOR, timeout_s=0)
    with raises(ValueError):
        MemGuard(MemGuardOptions(FLOOR)).run([])
    with raises(ValueError):
        MemGuard(MemGuardOptions(FLOOR)).wait()
    bad = tmp_path / "mi"
    bad.write_text("MemTotal: 1 kB\n")
    with raises(ValueError):
        MemGuard(MemGuardOptions(FLOOR), bad).avail_kib()


def test_from_namespace_reads_variant_or_floor() -> None:
    """The parsed command line picks the variant's floor or the given one."""
    parser = MemGuardOptions.parser()
    ns = parser.parse_args(["--variant", "rtx50", "--data-dir", str(ROOT), "--", "true"])
    assert MemGuardOptions.from_namespace(ns).floor_kib == 8 * GIB_KIB
    ns = parser.parse_args(["--floor-gib", "2.5", "--timeout", "9", "--", "true"])
    assert MemGuardOptions.from_namespace(ns) == MemGuardOptions(
        int(2.5 * GIB_KIB), timeout_s=9.0
    )


def test_stop_logs_guard_stops_as_errors_caller_stops_as_info(
    tmp_path: Path, caplog: LogCaptureFixture
) -> None:
    """A floor stop is an error in the log; a stop the caller asks for is info."""
    mi = _meminfo(tmp_path / "mi", 100)
    caplog.set_level(INFO, logger="tuned_common.mem_guard")
    guard = MemGuard(MemGuardOptions(FLOOR, interval_s=0.05, grace_s=1), mi)
    guard.start(["sleep", "60"])
    guard.stop(why="done")
    assert guard.wait() == 128 + SIGTERM
    assert [r.levelno for r in caplog.records] == [INFO]
    caplog.clear()
    _meminfo(mi, 1)
    assert MemGuard(MemGuardOptions(FLOOR, interval_s=0.05, grace_s=1), mi).run(["sleep", "60"]) == FLOOR_RC
    assert [r.levelno for r in caplog.records] == [ERROR]
