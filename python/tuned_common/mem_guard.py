"""Run a command under a wall-clock timeout and a MemAvailable floor.

On GB10 GPU memory is host RAM, so a GPU job drains MemAvailable; when it runs out
nvidia-smi hangs and gb10-health-gate reboots the node. This guard runs the command
in its own session and, if the timeout passes or MemAvailable drops below the floor,
sends SIGTERM to the whole process group, then SIGKILL after a grace period.

Blocking use: MemGuard(MemGuardOptions(...)).run(command, log) returns the rc. A server the caller
talks to while it runs: start() returns the Popen, a watcher thread guards it, and
stop() / wait() end it.

The floor is the variant's GPU_TUNED_MEM_FLOOR_GIB (devices/<variant>.conf): GB10's
GPU memory is host RAM, so it reserves more than a discrete-GPU variant. There is no
default: MemGuardOptions.variant_floor_kib(variant), or give the floor.

It also runs as a script from a vendored copy (Linux and WSL; it reads /proc/meminfo):

    python3 -I tuned/common-py/tuned_common/mem_guard.py \\
        (--variant gb10 [--data-dir DIR] | --floor-gib N) [--interval 1] \\
        [--timeout SECONDS] [--grace 10] [--log FILE] [--mem-log FILE] -- command...

--data-dir defaults to the vendored tuned/common-data beside common-py, or to the
tuned-common checkout this file is in.

Exit code: the command's own (128+N if a signal ended it), TIMEOUT_RC (124, as
timeout(1)) when the timeout stopped it, FLOOR_RC (120) when the floor stopped it,
128+N when the guard itself got SIGTERM or SIGINT (it stops the group first), 64 on
misuse.
"""

from datetime import datetime, timezone
from logging import ERROR, INFO, basicConfig, getLogger
from os import killpg
from pathlib import Path
from signal import SIGINT, SIGKILL, SIGTERM, signal
from subprocess import STDOUT, Popen, TimeoutExpired
from sys import argv
from sys import exit as sys_exit
from sys import path as sys_path
from threading import Event, Lock, Thread
from time import monotonic
from types import FrameType
from typing import IO, Optional

if not __package__:  # run as a script: make the tuned_common package importable
    sys_path.insert(0, str(Path(__file__).resolve().parent.parent))

from tuned_common.mem_guard_options import GIB_KIB, MemGuardOptions  # noqa: E402

logger = getLogger(__name__)

TIMEOUT_RC = 124
FLOOR_RC = 120


class MemGuard:
    """Runs one command, stopping its process group on a timeout or a low MemAvailable."""

    def __init__(
        self, options: MemGuardOptions, meminfo: Path = Path("/proc/meminfo")
    ) -> None:
        self.options = options
        self.meminfo = meminfo
        self.min_avail_kib: Optional[int] = None
        self.stopped_rc: Optional[int] = None
        self.proc: Optional[Popen[bytes]] = None
        self._files: list[IO[bytes] | IO[str]] = []
        self._mem: Optional[IO[str]] = None
        self._stop_lock = Lock()
        self._done = Event()
        self._watcher: Optional[Thread] = None

    def run(self, command: list[str], log: Optional[Path] = None) -> int:
        """Run <command> (output to <log> if given, else inherited) and return its rc."""
        self.start(command, log)
        return self.wait()

    def start(
        self,
        command: list[str],
        log: Optional[Path] = None,
        env: Optional[dict[str, str]] = None,
        cwd: Optional[str] = None,
    ) -> Popen[bytes]:
        """Start <command> in its own session under the guard and return it."""
        if not command:
            raise ValueError("no command given")
        if self.proc is not None:
            raise ValueError("this guard already started a command")
        out: Optional[IO[bytes]] = None
        if log is not None:
            out = open(log, "wb")
            self._files.append(out)
        if self.options.mem_log is not None:
            self._mem = open(self.options.mem_log, "a")
            self._files.append(self._mem)
        self.proc = Popen(
            command,
            stdout=out,
            stderr=STDOUT if out is not None else None,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
        self._watcher = Thread(target=self._watch, daemon=True)
        self._watcher.start()
        return self.proc

    def wait(self) -> int:
        """Wait for the command; its rc, or the guard's when the guard stopped it."""
        proc = self._started()
        rc = proc.wait()
        self._done.set()
        if self._watcher is not None:
            self._watcher.join()
        with self._stop_lock:
            for f in self._files:
                f.close()
            self._files = []
            self._mem = None
        if self.stopped_rc is not None:
            return self.stopped_rc
        return 128 - rc if rc < 0 else rc

    def stop(self, rc: int = 128 + SIGTERM, why: str = "asked to stop") -> None:
        """SIGTERM the process group, then SIGKILL it after the grace period.

        <rc> is what wait() then returns; the first stop's reason wins. The guard's own
        stops (FLOOR_RC, TIMEOUT_RC) are logged as errors, a caller's as info.
        """
        proc = self._started()
        with self._stop_lock:
            if self.stopped_rc is not None:
                return
            self.stopped_rc = rc
            level = ERROR if rc in (FLOOR_RC, TIMEOUT_RC) else INFO
            self._note(f"mem_guard: {why}; stopping process group {proc.pid}", level)
        self._signal_group(SIGTERM)
        try:
            proc.wait(timeout=self.options.grace_s)
        except TimeoutExpired:
            pass
        self._signal_group(SIGKILL)

    def avail_kib(self) -> int:
        """MemAvailable from <meminfo>, in kB."""
        with open(self.meminfo) as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1])
        raise ValueError(f"no MemAvailable line in {self.meminfo}")

    def _watch(self) -> None:
        """Sample until the command exits or the guard stops it; at least once, so a
        command that ends at once still has min_avail_kib."""
        proc = self._started()
        opts = self.options
        deadline = None if opts.timeout_s is None else monotonic() + opts.timeout_s
        while True:
            avail = self.avail_kib()
            if self.min_avail_kib is None or avail < self.min_avail_kib:
                self.min_avail_kib = avail
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            self._note(f"{stamp} avail_gib={avail / GIB_KIB:.1f}", None)
            if avail < opts.floor_kib:
                floor = opts.floor_kib / GIB_KIB
                why = f"MemAvailable {avail / GIB_KIB:.1f} GiB < {floor:.1f} GiB floor"
                self.stop(FLOOR_RC, why)
                return
            if deadline is not None and monotonic() >= deadline:
                self.stop(TIMEOUT_RC, f"timeout of {opts.timeout_s:g} s passed")
                return
            wait_s = opts.interval_s
            if deadline is not None:
                wait_s = max(0.0, min(wait_s, deadline - monotonic()))
            if self._done.wait(wait_s) or proc.poll() is not None:
                return

    def _note(self, message: str, level: Optional[int]) -> None:
        """A line in the memory log, if one is open; also logged at <level> unless None."""
        if level is not None:
            logger.log(level, message)
        if self._mem is not None and not self._mem.closed:
            self._mem.write(message + "\n")
            self._mem.flush()

    def _signal_group(self, sig: int) -> None:
        """Signal the command's process group; a group already gone is not an error.

        start_new_session makes the command its group's leader, so the group id is its
        pid, and stays valid for children left behind after the leader has exited.
        """
        try:
            killpg(self._started().pid, sig)
        except ProcessLookupError:
            pass

    def _started(self) -> Popen[bytes]:
        """The command's Popen; a programming error before start()."""
        if self.proc is None:
            raise ValueError("start() has not been called")
        return self.proc

    @staticmethod
    def main(args: list[str]) -> int:
        """The command-line entry point; see the module docstring. Misuse is rc 64."""
        basicConfig(level=INFO, format="%(message)s")
        parser = MemGuardOptions.parser()
        if "--" not in args or args.index("--") == len(args) - 1:
            parser.print_usage()
            return 64
        try:
            opts = parser.parse_args(args)
        except SystemExit:
            return 64
        try:
            guard = MemGuard(MemGuardOptions.from_namespace(opts))
        except ValueError as e:
            logger.error("mem_guard: %s", e)
            return 64
        guard.start(opts.command, opts.log)

        def forward(signum: int, frame: Optional[FrameType]) -> None:
            Thread(target=guard.stop, args=(128 + signum, f"got signal {signum}")).start()

        signal(SIGTERM, forward)
        signal(SIGINT, forward)
        rc = guard.wait()
        low = (guard.min_avail_kib or 0) / GIB_KIB
        logger.info("mem_guard: rc=%d, lowest MemAvailable %.1f GiB", rc, low)
        return rc


if __name__ == "__main__":
    sys_exit(MemGuard.main(argv[1:]))
