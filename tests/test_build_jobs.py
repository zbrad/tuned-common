"""Tests for BuildJobs.nproc and the GPU_TUNED_NPROC override of BuildJobs.default.

The expected counts are GNU nproc's, measured with coreutils 9.4 on a 20-CPU host on
2026-12-12 (234 combinations of OMP_NUM_THREADS, OMP_THREAD_LIMIT and taskset matched
BuildJobs.nproc there). Here the CPU count is fixed at 20 so the cases run anywhere.
"""

from typing import Optional

from pytest import MonkeyPatch, fixture, mark, raises

from tuned_common.build_jobs import BuildJobs


@fixture
def twenty_cpus(monkeypatch: MonkeyPatch) -> None:
    """This process may run on 20 CPUs, whatever the host has."""
    monkeypatch.setattr("tuned_common.build_jobs.process_cpu_count", lambda: 20)


@mark.parametrize(
    "threads,limit,count",
    [
        (None, None, 20),
        ("64", None, 64),
        ("4,2", None, 4),
        (" 3 ", None, 3),
        ("4, 2", None, 4),
        ("x", None, 20),
        ("0", None, 20),
        ("", None, 20),
        ("5x", None, 20),
        ("-2", None, 20),
        ("+4", None, 20),
        ("4 x", None, 20),
        (None, "2", 2),
        (None, "64", 20),
        (None, "x", 20),
        (None, "0", 20),
        ("8", "3", 3),
        ("8", " 5,", 5),
    ],
)
def test_nproc_reads_omp_variables_as_gnu_nproc(
    twenty_cpus: None, threads: Optional[str], limit: Optional[str], count: int
) -> None:
    """A valid OMP_NUM_THREADS replaces the count; a valid OMP_THREAD_LIMIT caps it."""
    env = {}
    if threads is not None:
        env["OMP_NUM_THREADS"] = threads
    if limit is not None:
        env["OMP_THREAD_LIMIT"] = limit
    assert BuildJobs.nproc(env) == count


def test_nproc_counts_cpus_this_process_may_use(monkeypatch: MonkeyPatch) -> None:
    """Affinity, not the host total: taskset -c 0-2 is 3 even on a bigger host."""
    monkeypatch.setattr("tuned_common.build_jobs.process_cpu_count", lambda: 3)
    monkeypatch.setattr("tuned_common.build_jobs.cpu_count", lambda: 20)
    assert BuildJobs.nproc({}) == 3


def test_default_uses_gpu_tuned_nproc_override(monkeypatch: MonkeyPatch) -> None:
    """GPU_TUNED_NPROC replaces nproc (for tests), as in bash."""
    monkeypatch.setenv("GPU_TUNED_NPROC", "12")
    assert BuildJobs.default() == 7


def test_default_without_override_uses_nproc(
    twenty_cpus: None, monkeypatch: MonkeyPatch
) -> None:
    """No override: nproc's 20 gives 17 jobs; OMP_NUM_THREADS=8 gives 5."""
    monkeypatch.delenv("GPU_TUNED_NPROC", raising=False)
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    monkeypatch.delenv("OMP_THREAD_LIMIT", raising=False)
    assert BuildJobs.default() == 17
    monkeypatch.setenv("OMP_NUM_THREADS", "8")
    assert BuildJobs.default() == 5


@mark.parametrize("value", ["abc", "08", "-4", "4.0"])
def test_default_non_integer_override_is_refused(
    monkeypatch: MonkeyPatch, value: str
) -> None:
    """A GPU_TUNED_NPROC that is not a canonical integer is an error, not a guess."""
    monkeypatch.setenv("GPU_TUNED_NPROC", value)
    with raises(ValueError, match="GPU_TUNED_NPROC"):
        BuildJobs.default()


def test_nproc_before_python_313_reads_the_affinity_mask(
    monkeypatch: MonkeyPatch,
) -> None:
    """Python 3.12 has no os.process_cpu_count: the same affinity count is used."""
    monkeypatch.setattr("tuned_common.build_jobs.process_cpu_count", None)
    monkeypatch.setattr("tuned_common.build_jobs.sched_getaffinity", lambda _: {0, 1})
    monkeypatch.setattr("tuned_common.build_jobs.cpu_count", lambda: 20)
    assert BuildJobs.nproc({}) == 2
