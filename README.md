# tuned-common

Shared build-tooling functions for the zbrad GB10/RTX40/RTX50 "tuned-builds"
fleet: `pytorch`, `llama.cpp`, `flash-attention`, `flashinfer`, `raft`,
`cuvs`, `faiss`, and downstream consumers that install a tuned torch wheel
into their own venv (`vllm`, `ComfyUI`, `open-webui`, ...).

**Design:** `docs/ARCHITECTURE.md` is the single design for how tuned repos build, test, package,
release and version, as numbered, checkable requirements; a repo's compliance is measured against it.

## Usage

Vendor a pinned copy into your repo (don't fetch at build time — keeps
builds reproducible/offline-capable). `tools/vendor.py`, run from a
tuned-common checkout, writes these, all tracked in git:

- `tuned/common.sh` (or a repo-root `tuned-common.sh` for repos with no
  `tuned/` dir, e.g. ComfyUI/vllm) — the library itself.
- `tuned/vendor.json` — the tuned-common commit synced (the merge base for
  the next sync) and what the last sync did to each file.
- `tuned/vendor.md` — the same record for people (the files the last sync
  changed), generated from `vendor.json`; never edit it by hand.
- `tuned/common-py/`, always: the `python/tuned_common` package.
- `tuned/common-data/`, only if the repo has created that directory (see below).

First-time setup, from a tuned-common checkout (Linux or Windows):

```bash
mkdir -p <repo>/tuned                        # and tuned/common-data to opt in
python3 tools/vendor.py --repo <repo> sync   # then commit what it wrote
```

Then source `common.sh` from your own `tuned/env.sh`, after setting your
repo-specific device/arch env vars:

```bash
source "${GPU_TUNED_SELF_DIR}/common.sh"
```

## Version style and loud failures

See `docs/VERSIONING.md` for the wheel version-label rule (current date form:
`gpu_tuned_local_version_dated`, `gpu_tuned_date_label`; previous counter form:
`gpu_tuned_local_version`, `gpu_tuned_tuning_label`, still accepted) and the research behind it. Sourcing `tuned-common.sh` also installs
an `ERR` trap so aborts under `set -e` are never silent (opt out: `GPU_TUNED_NO_ERR_TRAP=1`).
Run `bash tests/test_common.sh` before changing the library.
`tools/wheel_version_audit.py` audits published wheels against the rule (tests:
`python3 -m pytest tests/test_wheel_version_audit.py`); latest report: `docs/VERSION_AUDIT_2026-09-18.md`.
`docs/upstream-vs-tuned-versions.json` is a reference snapshot (as of 2026-10-11) of how each tracked
upstream tags and versions its releases, beside what our tuned release would be named; its
`tuned.expected` blocks are simulated. `tests/test_upstream_versions_doc.py` pins its structure.

`tools/upstream_sync.py` (with `docs/UPSTREAM_SYNC.md`) syncs a fork to a named upstream tag or pinned
commit: a read-only `plan`, `sync-default` (fork's GitHub mirror first via `gh repo sync`, then local pulls from it;
fast-forward only), and a gated `merge` (dry run unless `--apply`; never runs `git push`). `tests/test_upstream_sync.py` runs its tests on throwaway repos.

## Keeping a vendored copy in sync

```bash
python3 tools/vendor.py --repo <repo> check        # exit 1 if not origin/main's or vendor.md is stale, no changes made
python3 tools/vendor.py --repo <repo> sync         # merge up to origin/main, after git fetch
python3 tools/vendor.py --repo <repo> sync <ref>   # a specific commit instead (it must be on origin)
python3 tools/vendor.py --repo <repo> render       # rewrite vendor.md from vendor.json, no sync
```

A sync is a three-way merge with the recorded commit as the base, so local edits are kept or
merged, never silently overwritten; a conflict is refused and upstream's copy saved beside the
file. Before a file is installed, Python must compile and a `.conf`/`.env` must read as plain
`KEY="value"` lines; a merged shell file is refused, since checking it would need bash. Any
refusal leaves the recorded commit where it was. Full rules: the docstring of `tools/vendor.py`.

`vendor.py` replaced `sync-common.sh` on 2026-12-09. A consumer still carrying
`tuned/sync-common.sh` and `tuned/common.sh.sha` moves over with one `vendor.py sync`: it reads
`common.sh.sha` as the merge base and then removes those files and `common.sh.sync-report`.

## Functions

- `gpu_tuned_installed_cuda_toolkits` — list installed `/usr/local/cuda-<ver>` toolkits
- `gpu_tuned_resolve_cuda_home` — set `CUDA_HOME`/`PATH`/`CUDA_VERSION_COMPACT`
- `gpu_tuned_assert_platform <expected-uname-m> <label>` — fail loudly on a CPU-arch mismatch
- `gpu_tuned_assert_compute_cap <expected-cc> <label>` — fail loudly on a GPU mismatch (via `nvidia-smi`)
- `gpu_tuned_verify_arch <so> <expected-arch>` — confirm a `.so` embeds exactly one matching cubin arch
- `gpu_tuned_verify_cuda_compat <so> <expected-cuda-ver>` — confirm CUDA runtime major-version compat
- `gpu_tuned_embed_build_info <target> <variant> <package> <version> [hw-label] [repo-url]` — stamp a greppable build-info ELF section
- `gpu_tuned_protect_torch_pin <venv-dir> <exact-torch-version>` — guard a venv's tuned torch against being silently swapped by a companion package's exact pin

- `gpu_tuned_load_toolkit <data-dir> <variant> <toolkit-id>` — select a CUDA toolkit from `toolkits/<id>.env` (+ optional `<variant>-<id>.env`); exports `CUDA_VER`/`CUDA_TAG`/`CUDA_HOME`/`GPU_TUNED_TOOLKIT_LIB_DIR`. With no id it uses the highest *defined* toolkit (by declared CUDA version) and prints the full list and why; it never consults `/usr/local/cuda` or what is installed
- `gpu_tuned_verify_toolkit` — confirm the install matches its definition (nvcc release, libnccl2 package version)
- `gpu_tuned_verify_toolkit_libs <elf>...` — confirm cudart/cublas/cublasLt resolve under `CUDA_HOME` when run with the toolkit's own lib dir on `LD_LIBRARY_PATH`
- `gpu_tuned_check_mapped_libs <python> <strict|allow-identical> <venv-only-prefixes> <setup-code>` — after the caller's imports, every shared library is mapped from one file (WSL2's libcuda stub + driver-store pair counts as one) and the venv-only names from the venv

- `gpu_tuned_load_repo_env <file>` — source a repo's `tuned/repo.env` (CMake flags, paths, extra packages) and fail loudly, listing every key, if it changes, sets or unsets anything the shared device/toolkit files decided

See `tuned-common.sh` itself for full doc comments on each.

## Devices, toolkits and constraints (shared data)

- `devices/<variant>.conf` — hardware facts every consumer agrees on (`GPU_TUNED_VARIANT`,
  `GPU_TUNED_PLATFORM`, `GPU_TUNED_CUDA_ARCH`) and the canonical `GPU_TUNED_HW_LABEL` used in
  release titles. Used as is: there are no per-repo local override files. Keys that only one
  repo needs (BLAS paths, AOT flags, wheel URLs) are not part of this file.
- `toolkits/<id>.env` — one file per CUDA toolkit (`cu133`), the toolkit-versioned
  `CUDA_HOME` (never the unversioned `/usr/local/cuda` symlink), the `nvcc` release and the
  library versions the toolkit is built against. `toolkits/<variant>-<id>.env` overrides
  keys where the stack differs per variant. Record only values read from a real install.
  There is **no default toolkit**: a build uses the one it is told to (`CUDA_TAG=cu133` or
  `CUDA_VER=13.3`). With none named, `gpu_tuned_load_toolkit` fails and lists the defined toolkits;
  at a terminal it instead asks which of them to use, for that run only, and a script or CI run
  gets the error. Adding a toolkit therefore never changes what an existing consumer builds with.
  (An earlier `toolkits/DEFAULT` file is gone; a leftover copy in a consumer is ignored.) `cu134` has no
  `TOOLKIT_NCCL_VERSION` (the installed libnccl2 is the 13.3 build), so do not bundle libnccl2
  from a `cu134` build.
- `constraints/<variant>.txt` — Python package versions that every consumer of that variant
  must agree on, as a pip/uv constraints file (`uv pip install -c`): exact `name==version` pins
  only, each with its reason. A pin belongs here when one repo builds a binary against a package
  and another installs that package at run time (rtx50-win: `apache-tvm-ffi`, which
  flashinfer's precompiled modules link and vllm installs). Started 2026-11-12 with `rtx50-win`.

Each repo adds its own settings in `tuned/repo.env`, loaded last by `gpu_tuned_load_repo_env`.
It is tracked (a release must be reproducible) and may only add repo-specific keys: any attempt
to change the hardware, toolkit or `CUDA_*` values the shared files set is a loud, all-at-once error.

A consumer vendors these by creating `tuned/common-data/` and running `tools/vendor.py sync`;
without that directory the sync leaves it alone. `tuned/common-py/` always receives the
`python/tuned_common` package (since 2026-12-11; the shell library is moving onto it). The sync merges each file, keeps
local files upstream lacks, and removes a file upstream dropped only when the local copy is
unedited.

`gpu_tuned_verify_toolkit_libs` pins a test run, not a deployed machine: the runtime libs are
deliberately not bundled, so a target resolves them by its own loader configuration. On a host
whose `/usr/local/cuda` symlink follows the newest toolkit, `ld.so.conf` entries can satisfy the
lookup from the wrong version, which is why the check puts the toolkit's lib dir first.
