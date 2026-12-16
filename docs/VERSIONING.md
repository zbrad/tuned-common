# Wheel version style for tuned builds

Part of the fleet design in `ARCHITECTURE.md` (requirements E1-E8); this file holds the detail and the research.

**Rule (current, user decision 2026-12-15): the UTC stamp `<YYYYMMDDhhmm>`.** Every tuned
wheel and native release carries the UTC date and 24-hour time at which its label was
assigned (at packaging or at build, wherever E4 places it), written as one 12-digit
segment, with no sequence and no tag lookup:

```
<public version>+<variant>.cu<cuda>.<YYYYMMDDhhmm>
e.g.  2.15.0+gb10.cu134.202612152147       wheel
      v26.12.0-202612152147-gb10-cu134     native release tag
```

The user's reasons: a build date should be roughly when the binaries were built, packaged
or released, not HEAD's commit date ("i don't expect a build date to be relative to a repo
hashcode date"); and a re-package means "get rid of the bad one, and use this one instead",
so it gets a new, later label rather than the next number of an old date. It is one segment
because PEP 440 drops the leading zeros of a numeric local segment: checked with
`packaging`, `...20261215.0530` normalizes to `...20261215.530`, while `...202612150530`
stays as written. Every stamp ranks above every older `<YYYYMMDD>[.<seq>]` label, under
PEP 440 (12 digits against 8 in the first local segment) and in `NativeTag.newest`
(`DateLabel.sort_key`); stamps exist only after the cutover, so that is also their real
order. Rolled out in two phases: every reader first accepted the stamp (tuned-common `3f0e699`,
`970e38c`), vendored into the active tuned branches; then the allocator switched to the clock.
Branches still vendoring an older copy read no stamp until they are synced (listed in the
2026-12-15 rollout notes, not here).

**Older form (2026-10-11 to 2026-12-15), still read, never written:**
`<public version>+<variant>.cu<cuda>.<YYYYMMDD>.<seq>` (`2.15.0+gb10.cu134.20261010.0`), the
date being HEAD's UTC committer date and the sequence the lowest unused for that date.
Published labels are never renamed, so every reader still parses it. The rules below on the
variant, the toolkit, the public version and prefixes apply to both forms; the ones on
`<YYYYMMDD>` and `<seq>` describe the older form.

- `<variant>`: lowercase alphanumeric segments joined by `-` (`gb10`, `rtx50`,
  `rtx50-win`, `n1x-win`). **In this label the joiner is written `.`, not `-`**
  (`2.15.0+rtx50.win.cu134.20261105.0`), for two independent reasons: PEP 440
  normalizes `-` to `.` inside a local label, so a hyphen written here comes back
  out of the installed metadata as a dot and the filename stops matching the string
  we built; and the wheel **file name**'s own fields are hyphen-delimited
  (`<name>-<version>-<pytag>-<abitag>-<platform>.whl`), so a hyphen inside the
  version truncates the version field itself -- `gpu_tuned_check_wheel_label` reads
  `torch-2.15.0+rtx50-win.cu134.20261105.0-…` as version `2.15.0+rtx50` and refuses
  it (a test pins this).
  `gpu_tuned_variant_label` is the only place that substitution happens, and
  `gpu_tuned_local_version_dated` applies it for you: pass the variant as the device
  file spells it. The **release tag keeps the hyphen** (`v0.<date>.<seq>-rtx50-win-cu134`,
  where `-` is a field separator and PEP 440 does not apply), so one build's release
  title reads `rtx50-win` while its wheel reads `rtx50.win`. That is intended, and
  the two are not interchangeable spellings: a wheel label must never contain `-`,
  and a device name or tag must never contain `.`. Added 2026-11-05 with the
  `-win` variants (`devices/rtx50-win.conf`, `devices/n1x-win.conf`).
- `cu<cuda>`: CUDA toolkit, digits only, no dot (`cu134` for 13.4).
- `<YYYYMMDD>`: a real calendar date, not starting with `0`, as its **own purely
  numeric segment**. Intended source: the committer date (UTC) of the tuned
  commit, so rebuilding the same commit reproduces the label (the allocator that
  supplies it is a separate piece of work; until it exists the caller passes the
  date). It replaces the commit counter, so the "local `main` must equal
  `upstream/main`" precondition of the old rule does not apply to this form.
- `<seq>`: the build's sequence within that date. `0` is the first build, then `1`,
  `2`, ... Always written. Canonical integer, never zero-padded. The native release
  tag renders the same integer (`v0.<date>.<seq>`); both come from one sequence value.
  **Changed 2026-10-16 (user decision):** until then the first build omitted `.0`
  (`…20261010`). Wheels published that way are not renamed and stay valid: the parser
  reads a bare date as sequence 0, so `…20261010` and `…20261010.0` are the same label
  and the allocator treats the bare spelling as taken. PEP 440 sorts `<date>.0` above
  `<date>` (checked with `packaging`), so a `.0` build ranks above a bare one of the
  same date, as it should.
- The public version is **upstream's and is not touched**. That is deliberate: a
  version must satisfy what other packages require of the package (see "Why the
  public version and the distribution name stay upstream's").
- Lowercase, dot-separated, letters and digits only. No `-`, no `_`.
- An upstream-derived prefix segment is allowed before the tuned part
  (`+g44a0a3c96.gb10.cu134.20261010`): `setuptools_scm` dev versions (vllm)
  put `g<sha>` there. It must start with a letter, so it can never be a
  purely numeric segment that PEP 440 would rewrite. That prefix already makes
  local-label ordering *across* vllm builds depend on the sha text, which a
  date does not fix.
- The wheel filename, release tag, release title and installed metadata must all
  show the same string. Parse it with `gpu_tuned_date_label` (anchored on the
  preceding `.cu<cuda>.`; a bare digit match would also hit a public
  `2.15.0.dev20260911`), never with a hand-written regex.

### Where the label comes from

`gpu_tuned_allocate_date_label [dir] [remote]` prints the label for a build (Python
`ReleaseLabel.allocate`):

- **The UTC clock now**, `date -u +%Y%m%d%H%M` in effect: 24-hour, UTC whatever `TZ` says.
  It reads neither HEAD's date nor any tags, so it needs no network; `[dir]` and `[remote]` are
  accepted for the callers' sake and not used.
- **Allocate once per chain and record it** (E4): two calls a minute apart give two labels, so a
  later stage reads the recorded label and never calls the allocator again.
- **`GPU_TUNED_LABEL=<YYYYMMDDhhmm>`** gives the label instead, for a step that must carry one
  label through a rebuild (llama.cpp's `relabel.sh`). Only a valid stamp is accepted: the older
  form is read, never written, since a new `<YYYYMMDD>.<seq>` label would rank below every stamp.
- **`GPU_TUNED_LABEL_SEQ` is retired** and fails loudly if set, naming `GPU_TUNED_LABEL`, so a
  script that still sets it is found rather than silently given a different label.
- **Nothing reserves a label**, so two packagings of one repo, variant and toolkit in the same
  minute would name the same tag. The release gates and `gpu_tuned_publish_release` refuse a
  tag already on origin (`ReleaseRepo.tag_free`, failing closed when origin cannot be read);
  package again for a new minute.
- `gpu_tuned_label_text <label>` renders either form for a version suffix, and
  `gpu_tuned_label_seq` still reads the older form's sequence (0 for a stamp).

### Previous rule (2026-09-18 to 2026-10-11), retired

`<public version>+<variant>.cu<cuda>.tuning.<N>`, `N` = `git rev-list --count
main..HEAD`, built by `gpu_tuned_local_version`, parsed by `gpu_tuned_tuning_label`.
**Removed 2026-12-12 (user decision):** no consumer used the counter any more, so
`gpu_tuned_local_version`, `gpu_tuned_tuning_label`, `gpu_tuned_tuning_count`,
`gpu_tuned_check_main_current`, `GPU_TUNED_ALLOW_STALE_MAIN` and the
`GPU_TUNED_ALLOW_COUNTER_LABEL` publish override are gone; the audit's `conforming` class
became `counter`, which describes published wheels and is never accepted. Wheels already published in that form, and the older `tuning.vN` form
(pytorch's tags use `tuning-vN`), are **not renamed** because consumers pin exact URLs.
Why it changed: the counter needed a hand-run `git fetch upstream main:main` before every
build and was inflated by 21-485 when forgotten (found 2026-09-18), and the user wanted a
shorter version string (dropping the `tuning.` marker; the `<variant>` already marks the
wheel as ours) that is meaningful at a glance. Ordering is verified in
`tests/test_wheel_version_audit.py`: every date label sorts above every `tuning.N`,
`tuning.vN` and the bare `+gb10`, and `<date>.2 < <date>.10`.

**Publish-time check (2026-10-11).** `gpu_tuned_publish_release` runs `gpu_tuned_check_wheel_label`
on every `.whl` asset before `gh` is called, and refuses unless the file name carries the date
form. No label, `+cu133`, `tuning.N` and `tuning.vN` are refused. (Until 2026-12-12,
`GPU_TUNED_ALLOW_COUNTER_LABEL=1` let a repo not yet migrated publish the counter form, with a
warning; it was removed with the counter code, and setting it now changes nothing.) The check
is plain bash, because consumers vendor only `common.sh`, not `tools/`; a pytest case runs it
beside the audit's `DATED` class so the two cannot drift. It reads the file name only.

## Why the public version and the distribution name stay upstream's

Considered and rejected 2026-10-11: giving tuned artifacts their own version space
(`v0.<date>...`) or a `-tuned` distribution name. Tested with `packaging` 26.3 and with
pip and uv 0.11.3:

- A wheel versioned `2.15.0+gb10...` satisfies `==2.15.0`, `>=2.4`, `>=2.13,<2.16`,
  `~=2.15.0` and `==2.15.*`; a `0.20261010.0` wheel fails all five.
- A renamed distribution (`torch-tuned`) that declares `Provides-Dist: torch (==2.15.0)`
  still fails `consumer requires torch==2.15.0` in both pip and uv: neither honors
  `Provides-Dist`. With network access pip would instead fetch PyPI's `torch` and install
  both over the same `torch/` directory (inferred, not tested).
- In `~/gh/vllm/.venv`, 10 installed packages require torch outside of extras: 3 are ours
  (vllm, vllm-flash-attn, flashinfer-python) and 7 are third-party
  (compressed-tensors, humming-kernels, quack-kernels, tilelang, tokenspeed-mla,
  torch_c_dlpack_ext, xgrammar). Renaming would mean forking all seven. vllm itself reads
  the version at runtime in about 50 `is_torch_equal_or_newer` calls (floors up to 2.12).
- So the only way to a clean tuned version number is a two-wheel split (an empty
  upstream-named shim depending on a renamed payload), which doubles every wheel and was
  not built. Not adopted.

## Why (PEP 440 facts, verified with `packaging` 26.2; written for the counter form, still applies)

1. **Allowed characters.** A local label is ASCII letters, digits and `.`. `-` and
   `_` are accepted on input but normalized to `.`, and case is lowercased. So
   `tuning-v34` and `tuning.v34` are the same version, and a wheel filename
   always shows the dotted form (a raw `-` can't appear in a filename anyway,
   because `-` separates the filename fields). Any script that builds a tag or
   greps for the dashed form disagrees with the wheel it just built.
2. **Ordering.** The label is split on `.` into segments. A purely numeric
   segment compares as an integer and sorts *above* any alphanumeric segment;
   an alphanumeric segment compares as text. So a counter fused with letters
   (`v9`, `tuned9`) misorders at digit boundaries: `tuning.v10 < tuning.v9`
   and `tuned100 < tuned10` (both verified). `tuning.9 < tuning.10 < tuning.100`
   sorts correctly. We are already at 149 (flashinfer) and 539 (vllm).
3. **Numeric segments are normalized, so leading zeros are dangerous.**
   `1.0+x.tuning.007` normalizes to `1.0+x.tuning.7` (verified), while an
   alphanumeric segment such as `v007` is left alone. A filename containing
   `007` then no longer matches the version in its own metadata. This is a
   real-world failure: NVIDIA's Jetson torch wheels
   (`2.5.0a0+872d972e41.nv24.08.17622132`) were rejected by `uv` with "wheel
   version does not match filename" in a
   [forum thread](https://forums.developer.nvidia.com/t/installing-pytorch-on-our-jetson-agx-orin-fails-with-wheel-version-does-not-match-filename/378289).
   The thread only reports the mismatch (the user renamed the wheel); the
   leading-zero cause is our inference, confirmed by the normalization test
   above (`nv24.08` -> `nv24.8`).
4. Switching from `tuning.vN` to `tuning.N` stays monotonic: a numeric segment
   sorts above the old alphanumeric `vN` one (verified), and a higher `cuNNN`
   segment wins regardless of the counter.

## What other packages do (research, 2026-09-18)

| package | local label | style |
|---|---|---|
| PyTorch ([uv docs](https://docs.astral.sh/uv/guides/integration/pytorch/)) | `2.11.0+cu130`, `+cpu` | one fused platform tag |
| vLLM (`setup.py`) | `+cu129`, `+rocm…`, `+cpu`, `+tpu`, `+precompiled`; dev builds `+g<sha>` | one fused tag |
| FlashInfer (release CI) | `FLASHINFER_LOCAL_VERSION=<cuda label>`, e.g. `cu130` | one fused tag |
| flash-attention (Dao-AILab CI) | `+cu12torch2.8cxx11abiFALSE` | fused letters and digits |
| Astral GPU indexes ([uv docs](https://docs.astral.sh/uv/guides/integration/pytorch/)) | `+cu.12.8.torch.2.11` | dot-separated, numeric segments |
| NVIDIA Jetson torch ([docs](https://docs.nvidia.com/deeplearning/frameworks/install-pytorch-jetson-platform/index.html)) | `2.5.0a0+872d972e41.nv24.08.17622132` | sha + `nv<YY>.<MM>` + build number |
| Debian/Ubuntu Python packages | `1.7+build1`, `2.7.7+ubuntu5.2` | Debian style |

Most projects use one fused tag and none carries a running counter, so there is
no ecosystem convention to copy for the counter; the rules above come from
PEP 440 itself ([spec](https://peps.python.org/pep-0440/); further reading:
[Quansight overview](https://labs.quansight.org/blog/python-wheels-from-tags-to-variants)).

## Known limitations

- `cu<cuda>` is a fused alphanumeric segment (the ecosystem convention), so it
  compares as text: `cu1310` (CUDA 13.10) sorts below `cu134` (verified). Not a
  problem until CUDA reaches two-digit minors; revisit then (`cu.13.10`).
- Non-wheel artifacts (raft/cuvs/faiss/llama.cpp tarballs) are outside PEP 440. Until 2026-10-15 raft, cuvs and faiss named
  them `v<ver>-<variant>-<cuda>-g<sha>`; that was a holdover and is superseded: native releases use the date label,
  `v0.<YYYYMMDD>.<seq>-<variant>-cu<cuda>` (`gpu_tuned_native_tag`, `ARCHITECTURE.md` E2). The `-` and `_` rule above is
  about wheel versions, where PEP 440 rewrites them to `.`; a native tag is not normalised, but `-` already separates its
  version, variant and toolkit fields, so the sequence stays dot-separated.

### Native tags name the upstream version (user decision 2026-11-13)

Once an upstream makes real releases, the `0` in `v0.<date>.<seq>` misleads (llama.cpp tagged `v1.0.0`
on 2026-11-13; our build of it already reported `1.0.0-dev`). A native tag may now lead with the upstream
release the source is based on, in the same position a wheel's public version has:

```
v<upstream-version>-<YYYYMMDD>.<seq>-<variant>-cu<cuda>     e.g. v1.0.0-20261114.0-rtx40-cu134
<name>-<upstream-version>-<YYYYMMDD>.<seq>-<variant>-cu<cuda>.tar.gz
```

- `gpu_tuned_native_tag <variant> <cuda-tag> <label> <upstream-version>`; with no fourth argument it still
  writes the older `v0.` form, so a repo migrates when its scripts pass the version. The version is
  1-4 dot-separated canonical integers (no `-dev`, no `rc`), taken from upstream's own source by the
  repo's build script, never typed by hand. `0` alone is refused: that is the unversioned form.
- Date and sequence are unchanged: one sequence per date across the repo, shared by both forms.
- Newest: ranked by upstream version (numeric per component), then date, then sequence
  (`gpu_tuned_newest_release_tag`); an older-form tag counts as version 0, so every versioned
  release ranks above it. Consumers that pick a newest release by hand (llama.cpp `install.sh`,
  zbrad/ollama's scripts) must use the same rule.
- Published `v0.` releases keep their names; nothing is re-tagged.
- Migrated: llama.cpp (2026-11-13). Not yet: nccl, faiss, ollama. nccl's `tuned/env.sh` finds its
  upstream version with `git describe --match 'v[0-9]*.[0-9]*.[0-9]*-[0-9]*' --exclude 'v0.*'`, which
  would match our own `v2.32.6-<date>...` tags; change that exclude before nccl migrates.

### SemVer tags and release/dev channels (user decisions 2026-11-16; dropped 2026-12-12)

**Dropped 2026-12-12 (user decision): the 2026-11-13 form above is the one native tag form.**
No release ever used the SemVer form (no tag of that shape in the zbrad native or wheel repos, checked
with `git ls-remote --tags`) and no consumer script called its writer or asked for a channel. So
`gpu_tuned_native_semver_tag`, `gpu_tuned_upstream_channel`, the `[release|dev]` argument of
`gpu_tuned_newest_release_tag` and the SemVer reader branches were removed:
`gpu_tuned_native_tag_fields` now prints five fields, `<version> <date> <seq> <variant> <cuda-tag>`. A
SemVer-shaped tag now carries no date label, so the release-tag check refuses it.
`GPU_TUNED_PRERELEASE` (publish as a GitHub pre-release, never marked Latest) is not part of this and
stays. The first problem named below is still open: a build of upstream's main past a release still
names that release in its tag. The rest of this section is the record of the dropped design, not
current behaviour.

The 2026-11-13 form has two problems. A build of upstream's main 72 commits past v1.0.0 still reads
`v1.0.0-<date>...`, as if it were v1.0.0. And under SemVer `v1.0.0-20261115.1` is a *pre-release of*
1.0.0, so it sorts below v1.0.0. The SemVer form puts our identity in build metadata (after `+`, ignored
for precedence) and marks builds between upstream releases as dev pre-releases:

```
release  v<X.Y.Z>+<YYYYMMDD>.<seq>.<variant>.cu<cuda>              v1.0.0+20261116.0.gb10.cu134
dev      v<next>-dev.<build>+<YYYYMMDD>.<seq>.<variant>.cu<cuda>    v1.0.1-dev.12431+20261116.0.gb10.cu134
```

- **The channel follows from the source** (`gpu_tuned_upstream_channel <dir> <upstream-ref>
  [<declared-version>]`): the upstream base is `git merge-base HEAD <upstream-ref>`; the build number is
  `git rev-list --count <base>` (upstream's own `b<N>`; our commits are not counted); the last release is
  the highest upstream tag that is exactly `v<X>.<Y>.<Z>` and an ancestor of the base. The base *is* that
  release's commit: release channel. Anything after it: dev, with `<next>` = the release's patch plus one,
  or the version upstream's source declares when that is higher. Fails closed on a shallow clone, an
  unreadable ref or no release tag (fetch upstream's tags).
- `gpu_tuned_native_semver_tag <variant> <cuda-tag> <label> <X.Y.Z> [<dev-build>]` writes it;
  `gpu_tuned_native_tag_fields` reads all three dated forms (version, channel, build, date, seq,
  variant, cuda). The two older forms predate channels and read as release.
- Newest (`gpu_tuned_newest_release_tag <variant> <cuda> [release|dev]`, default `release`): SemVer
  precedence (a release above the dev builds of its version; dev builds by build number), then date,
  then sequence. `release` never returns a dev build, and does not fall back to a pre-date tag when dev
  builds exist.
- Dev builds are published as GitHub pre-releases (`GPU_TUNED_PRERELEASE=1` at `release.sh`, carried
  in the ready-marker), so GitHub never marks them Latest.
- Installers default to `release` and never switch to dev on their own (`--channel`, `--tag`, `--list`,
  `--help`); a `+` in a download URL is written `%2B`, as the wheel repos already do.
- `gpu_tuned_native_tag` is unchanged; a repo opts in by calling the SemVer writer. Not yet migrated:
  llama.cpp, ollama (next). The PowerShell port (`windows/tuned-common.ps1`) does not read the
  2026-11-13 form or this one yet.

## Enforcement

- `gpu_tuned_local_version_dated <variant> <cuda> <YYYYMMDD> [<seq>]` builds the
  current label and **fails loudly** on a bad variant or CUDA tag, an impossible or
  zero-led date, or a non-canonical sequence. `gpu_tuned_valid_date <YYYYMMDD>` is its
  date check. `gpu_tuned_date_label <version>` extracts `<YYYYMMDD>[.<seq>]` (anchored,
  never fails). Wheel scripts call these.
- The counter form's builders and checks (`gpu_tuned_local_version`,
  `gpu_tuned_tuning_count`, `gpu_tuned_check_main_current`, `gpu_tuned_tuning_label`)
  were removed 2026-12-12; see "Previous rule" above.
- These are covered by `tests/test_common.sh` (run it before every change to this
  library).
- This library also installs a loud-failure `ERR` trap when sourced, so any
  abort under `set -euo pipefail` prints the failing command and call stack
  instead of exiting silently. Opt out with `GPU_TUNED_NO_ERR_TRAP=1`.

## Backfill (existing releases that predate this rule)

Published tuning-marked releases as of 2026-09-18 (none is renamed: consumers pin
these exact URLs):

| repo | tags |
|---|---|
| pytorch | `v2.15.0+gb10.cu133.tuning-v29`, `v2.15.0+gb10.cu134.tuning-v34` (tag dashed, wheel filename dotted) |
| flash-attention | `…cu133.tuning.v21`, `…cu134.tuning.v44` |
| flash-attention-vllm | `…cu133.tuning.v39`, `…cu133.tuning.v47`, `…cu134.tuning.v50` |
| flashinfer | `…cu133.tuning.v28`, `…cu134.tuning.v149` |
| vllm | `…cu134.tuning.v539` |

The legacy counters are not comparable with `tuning.<N>` beyond ordering: the labels
published 2026-09-11 to 2026-09-18 were computed while local `main` was stale after the
upstream merges (for example flashinfer `v149` includes 118 upstream commits; the same tree
counts 33 once `main` is fast-forwarded). A numeric `tuning.<N>` still sorts above every
legacy `tuning.vN` (verified for the latest release of each repo).

New builds then used `tuning.<N>` (the date form replaced it on 2026-10-11). A one-time audit of *every* published wheel and tag
(including releases older than the tuning marker) against this rule is a
tracked todo, not yet done.
