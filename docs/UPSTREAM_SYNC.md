# Syncing a tuned fork with its upstream

How a tuned fork moves to a newer upstream point, and the tool that automates the safe
parts: `tools/upstream_sync.py` (a Python port of `upstream-sync.sh`, 2026-12-11). The reasoning comes from
[upstream-vs-tuned-versions.json](upstream-vs-tuned-versions.json) (how each upstream tags
and versions, a snapshot) and the real `plan` runs recorded below.

**The tool never runs `git push`, forces, deletes, or switches your branch.** `plan` changes
nothing. `merge` is a dry run unless `--apply`. The one remote change it makes is
`sync-default`'s server-side fast-forward of the fork's default branch (`gh repo sync`, never
`--force`); everything else only moves local refs.

## The model

Two things are called "sync", and they are separate:

1. **The mirror.** The fork's default branch (`main`/`master`) is kept a pure copy of
   upstream's. It exists so `git diff main..tuned-builds` shows only our work. It moves
   *fast-forward only*, **GitHub first, then local**: `gh repo sync` updates the fork's
   mirror on GitHub, then the local branch just pulls from `origin`. The fork's mirror is the
   authority and local only follows it, so local can never run ahead of it.
2. **The tuned branch** (`tuned-builds`) moves to a *named upstream point* by a merge: a
   stable **tag**, or a **pinned commit** of upstream's default branch.

### Why tags, and not "the release branch"

Seven of the ten upstreams cut releases on a branch that is not their default branch, so a
release tag is **not** an ancestor of main (vllm, pytorch, flashinfer, both flash-attentions,
cuvs, raft). Tags exist for every upstream; release branch names differ and for vllm I could
not find one. So the unit of sync is the tag. A patch release is just the next tag.

### A merge can only add commits

Merging `v2.14.1` into a branch that already carries 2.15-dev work does not make it 2.14.1;
it adds 45 cherry-picks to main. So a merge is only a valid "move to this release" when the
tag already contains everything we carry from upstream's default branch. The tool checks
exactly that (the **carry gate**). Where it fails, you have two real options:

- **Pin** an upstream-main commit (`--pin <sha>`): merge a specific, named point of main.
- **Rebuild on the tag** (manual, below): a cherry-pick rewrite of our commits, then a
  force-push. Not automated; each push needs your approval.

### Tuned branches follow release tags only (decided 2026-12-14)

The user's rule from 2026-12-14: `tuned-builds` (and any other tuned branch that releases)
merges **only upstream release tags**, never upstream main, so every release is named after
an upstream release and the next tag can always be merged (the carry gate passes). `--pin`
of an upstream-main commit is for a short-lived experiment branch that is never merged back
into a tuned branch. Building output for several versions is kept apart by folders
(`tuned/build/...`, `tuned/releases/`), not by more branches.

A tuned branch that already merged main past a release (vllm's `tuned-builds` merged
`bb0f90db10`, 705 commits past where v0.35.0's branch left main) moves to the release on a
**new branch**, not by a force-push: `tuned-builds-0.35.0` was cut from its last tag merge
(v0.34.0), v0.35.0 merged by hand, and the fork's later commits cherry-picked with `-x`
(zbrad/vllm, 2026-12-14). Its wheel is named after the release (0.35.0+<label>):
`tuned/upstream_version.py` there checks that HEAD holds no upstream-main commit the tag
lacks.

**Exception: flash-attention-vllm follows the commit a vllm release pins** (user,
2026-12-26). vllm-project/flash-attention publishes no usable release tags (the newest,
v2.6.2, is years behind); each vllm release instead names one upstream-main commit in
`cmake/external_projects/vllm_flash_attn.cmake` (`GIT_TAG`). That commit is this repo's
release point: its `tuned-builds` merges it with `merge --pin <sha>`, only when a vllm
release tag pins it (an rc tag's pin only for a pre-release build, as vllm's own rc
exception below; never a pin from vllm main), and the release notes name the vllm release. First use: cb32b88131 (vllm v0.36.0), merged onto the previous pin b273a02621 as
zbrad/flash-attention-vllm 237808ab (9 upstream commits, carry gate ok).

**Exception: upstream-main commits ahead of the next tag, named one by one** (user). A
named upstream-main commit may be taken onto a tuned branch ahead of the release that will
contain it, only with the user's approval for that commit; its release notes list each one,
say it was taken before the upstream release, and say what was left out. When the release
lands, its merge absorbs them (check for duplicates then). So far:
- zbrad/flashinfer `tuned-builds` (2026-12-19): `be15e7640` (#10845), `ed8f87d57` (#10908)
  and their prerequisites `b37daecc1` (#9395), `68f409e0e` (#9422), `9f55d1979` (#10648).
- zbrad/vllm `tuned-builds-0.36.0` (2026-12-24): merges the **pre-release tag v0.36.0rc2**
  (an rc tag is allowed for a build published as a pre-release, named 0.36.0rc2+<label>),
  plus Mistral 5 NemoChonk #75326, #75716, #75682, #75718 cherry-picked from main. vllm
  v0.36.0 (2026-12-24) adds only two CI commits to rc2 and none of the four.

## Per-repo policy, from `plan --fetch` on 2026-10-11

| Repo | Strategy | Newest stable tag | Result today |
|---|---|---|---|
| llama.cpp | tag | v0.6.0 | **ready**: carry ok, gain 238 |
| ollama | tag | v0.40.3 | **ready**: carry ok, gain 229 |
| faiss | tag | v1.15.1 | already contained, nothing to merge |
| vllm | tag | v0.31.0 | carry ok (gain 514), **blocked by the counter-label rule** (~27 inflation) |
| flashinfer | tag | v0.7.1 | carry ok (gain 262), **blocked by the counter-label rule** (~49) |
| cuvs | pin (main alpha) | v26.10.00 | tag lacks 15 main commits; move together with raft and faiss |
| raft | pin (main alpha) | v26.10.00 | tag lacks 9 main commits; move together with cuvs and faiss |
| flash-attention | pin | v2.8.3.post1 | tag lacks 577 main commits; also counter-label |
| flash-attention-vllm | vllm's pin (2026-12-26, above) | v2.6.2 | tag lacks only 20 (patch-aware; 1001 by sha: upstream rewrote main); also dirty tree + counter |
| pytorch | pin | v2.14.1 | tag lacks 1920 main commits; also dirty tree + counter |

Decisions this table does **not** settle (they are yours): pytorch's pin commit (needs a look
at which main-only commits GB10 depends on); whether cuvs/raft/faiss move together to the
26.12 line or stay on a pin. (flash-attention-vllm's tag-versus-pin was settled 2026-12-26: vllm's pin.)

### The counter-label rule (removed 2026-12-12)

The tool used to refuse a release-branch tag merge in a repo whose wheel label still came from
`git rev-list --count main..HEAD` (override `--allow-counter-release-tag`), because a release
tag's cherry-picks inflated that counter. No repo builds the counter label any more and its code
is gone from tuned-common (`docs/VERSIONING.md`), so the rule and the option were removed too.

## Procedure for one repo

Do this on the repo's owner node (tracked changes are made only there; see your fleet
ownership list). Replace `<repo>` and the options with the repo's row above.

```bash
T="python3 $HOME/gh/tuned-common/tools/upstream_sync.py"

# 1. Look first. Fetches the default branch and the stable tags, changes nothing else.
$T plan --repo ~/gh/<repo> --fetch [--default-branch master] [--tag-re REGEX]

# 2. Refresh the mirror: the fork on GitHub first (gh repo sync), then local pulls from origin.
#    All local checks run before anything is changed; the GitHub hop is a fast-forward only.
$T sync-default --repo ~/gh/<repo>          # --no-remote skips GitHub and follows upstream directly

# 3. Dry-run the merge, then do it.
$T merge --repo ~/gh/<repo> --tag vX.Y.Z            # or --pin <sha>
$T merge --repo ~/gh/<repo> --tag vX.Y.Z --apply

# 4. Build and verify (the repo's own build and release scripts), then push with approval.
```

`merge --apply` does, in order: refuses unless the tree is clean and you are on the tuned
branch; creates `tuned-builds-backup-<date>`; `git merge --no-ff --no-commit <tag>`; settles the two mechanical conflict kinds inside the
quarantine homes (`rules_advisory/`, `rules_local/`, `advisory_github/`, `ignored_tracked/`): a file
upstream added inside a directory the fork moved whole (UA, already placed in the home by git's
directory-rename detection: kept there) and a file upstream deleted that the fork had moved (UD:
the moved copy is deleted), listing each; any other conflict stops (exit 3); checks the fork markers; commits only if they pass. It then runs the dotfiles repo's
`common/quarantine_instructions.py --apply` on the result, which moves any agent rule file or
upstream automation the merge brought back to `rules_advisory/`, `rules_local/` or
`advisory_github/` in a commit of its own (J5, J7). That script is a hard dependency:
`merge --apply` exits 2 before changing anything if `DOTFILES_DIR` is unset or the script is
missing. Next, `tools/ignored_tracked.py --apply --unreviewed` moves any tracked file that now
matches one of the repo's own `.gitignore` rules to `ignored_tracked/`, in a commit of its own
(J6), and asks for a review before release: a file a build or import reads by path goes back with
`--keep PATH`. It then prints the stamp base, which reads
`nearest <tag>+0` because the upstream ref is now the tag itself. It never pushes.

### Branches of a quarantined fork (decided 2026-10-21)

A fork's published default must not ship upstream's agent rule files, so it cannot be a mirror.
Three branches, with fixed names across all forks:

| Branch | What it is | Moved by |
|---|---|---|
| `upstream_mirror` | pure copy of upstream's default branch, rule files included; never checked out for work | `sync-default` (`gh repo sync --branch upstream_mirror`, fast-forward only, never `--force`; GitHub's sync takes upstream's default whatever the branch is called, see the experiment below) |
| `current` | the fork's **public default**: merge-forward of `upstream_mirror` plus the quarantine commit and the README notice. Never rebuilt or force-pushed. `main`/`master` are retired in forks. | `merge --branch current --pin upstream_mirror --apply`, or `quarantine --branch current --apply` when it already contains upstream |
| `tuned-builds` | our build changes, merged from upstream tags | `merge` |

```bash
$T sync-default --repo ~/gh/<repo>                                     # refresh upstream_mirror
$T merge --repo ~/gh/<repo> --branch current --pin upstream_mirror --apply   # merge forward, quarantine, notice
# push current with approval
```

`sync-default` refuses a mirror branch that carries a quarantine commit (exit 4). After a
quarantine, `merge --apply` and `quarantine --apply` put a fork notice at the top of
`README.md` (marker `<!-- fork-notice -->`, own commit, added once); a repo without
`README.md` is told to add it by hand. If upstream edits the README's first lines the merge
conflicts there: keep both and re-run to restore the notice. `current` needs branch protection
(see the experiment), and nobody uses GitHub's web Sync fork on it.

Migration per fork: `python3 tools/migrate_fork_to_current.py --repo ~/gh/<repo>` (dry run; `--apply` to do it,
`--retire-old` to also delete the old mirror branch `main`/`master`). It checks the fork and its
GitHub parent, builds `upstream_mirror` and `current` (in a scratch worktree), pushes both as new
branches, sets `current` as the GitHub default, protects it (pull request required), protects
`upstream_mirror` and the working branches (every `tuned-builds*` branch on origin, and the
checkout's own branch if origin has it) against force push and deletion (admins included, no PR
requirement, so the mirror's fast-forward sync and our pushes still work), and sets `origin/HEAD`. The old
branch is deleted only if contained in `upstream_mirror`, no PR is open, and `current` is already
the GitHub default. Done so far (checked 2026-10-30 with `gh api`: GitHub default `current`, pull
request required on it; date is the quarantine commit's): sqlite (2026-10-21; its GitHub default was
`tuned-builds`, not the mirror), llama.cpp, ollama, flash-attention, flashinfer, hermes-agent,
NeMo-Agent-Toolkit, pytorch, flash-attention-vllm (all 2026-10-22 UTC), vllm (2026-10-30; its
default had been switched to `tuned-builds` with no `current`, and was moved back because a sync
without `--branch` targets the GitHub default, and `tuned-builds` has no pull-request requirement),
cuvs (2026-12-11, the first run of `migrate_fork_to_current.py`; no rule files to move, so `current`
is the mirror plus the README notice; old `main` kept, contained in `upstream_mirror`), pyzmq
(2026-12-11; `AGENTS.md` moved to `rules_advisory/agent_guidance.md`; its working branch is
`ipc-builds`, which the tool does not protect, so it was protected by hand the same way;
old `main` kept), raft (2026-12-11; nothing to move; old `main` kept).
Also 2026-12-11: faiss (upstream had since added `AGENTS.md` and
`.agents/skills/faiss-contributing/SKILL.md`, both moved to `rules_advisory/` unchanged),
nccl (old default `master`) and open-webui (GitHub retargeted its 3 open dependabot PRs
to `current`); old defaults kept, each contained in `upstream_mirror`. Every fork on the
z1 list is now migrated. A clone's old default needs `git remote set-head origin -a`. Verified 2026-10-21 on sqlite (empirical): with that protection on, `git push --force` and
`--delete` on `upstream_mirror` and a force push to `tuned-builds` were rejected (GH006), and
`upstream-sync.sh sync-default` still fast-forwarded the mirror via `gh repo sync` (99774ca002 ->
ac429ff804). Verified 2026-10-22 on sqlite (empirical): updating the protected `current` by pull request works.
Reproduce, from a scratch worktree so the main checkout is not switched:
`git branch current-next origin/current; git worktree add <dir> current-next;`
`upstream_sync.py merge --repo <dir> --branch current-next --pin <upstream_mirror sha> --default-branch <upstream default> --apply`
(local only, 2-parent merge), `git push origin current-next`, `gh pr create --base current --head current-next`,
`gh api -X PUT repos/<fork>/pulls/<n>/merge -f merge_method=merge` (required approvals is 0; admins are bound
by the PR requirement but may merge their own PR). Result: `current` got a 2-parent merge commit
(056d688aaa), `upstream_mirror` is an ancestor of `current`, 0 rule files outside the two homes. Running it
found two tool bugs, both fixed with regression tests: a marker with zero occurrences aborted the merge
(`git grep` exit 1 under pipefail), and `merge --apply` failed in a linked worktree (`.git` is a file).

#### Experiment: renaming the default branch does not stop GitHub's sync (2026-10-21)

Claim tested: a fork whose default branch has a name upstream does not use (here `current`) cannot
be synced from upstream. Result (empirical, GitHub API, not the web button): **false**. The
`merge-upstream` endpoint merges upstream's *default branch* into whatever fork branch is named.
Branch protection with a required pull request and `enforce_admins` **does** stop it.

Rerun (throwaway fork of the public `octocat/Hello-World`, whose history is 3 commits; the
fork was left to the account owner to delete):

```bash
gh repo fork octocat/Hello-World --clone=false          # -> <you>/Hello-World
gh api -X POST repos/<you>/Hello-World/git/refs -f ref=refs/heads/current -f sha=553c2077f0edc3d5dc5d17262f6aa498e69d6f8e
gh api -X PATCH repos/<you>/Hello-World -f default_branch=current
gh api -X POST repos/<you>/Hello-World/merge-upstream -f branch=current
# observed: {"message":"Successfully fetched and fast-forwarded from upstream octocat:master.","merge_type":"fast-forward",...}
# diverged (one commit added to current first): "merge_type":"merge", the branch gets a 2-parent merge commit
gh api -X PUT repos/<you>/Hello-World/branches/current/protection --input - <<< '{"required_status_checks":null,"enforce_admins":true,"required_pull_request_reviews":{"required_approving_review_count":0},"restrictions":null,"allow_force_pushes":false,"allow_deletions":false}'
gh api -X POST repos/<you>/Hello-World/merge-upstream -f branch=current
# observed: HTTP 422 "protected branch 'current' check failed: Changes must be made through a pull request."
```

Not tested: the web "Sync fork" button itself (assumed to use the same endpoint; unverified), and
whether protection also blocks it.

### The gates, and the exit status

| Exit | Meaning |
|---|---|
| 0 | ok (or nothing to do) |
| 1 | usage, or not a fork |
| 2 | preflight: dirty tracked tree, not on the tuned branch, or a merge already in progress; for `sync-default`: `gh` missing or not authenticated, or the checked-out branch is the default branch; for `merge --apply`: git refused to start the merge (e.g. untracked files it would overwrite). Nothing is changed, git's message is shown and the backup branch is removed |
| 3 | merge conflict. The merge is **left in progress**; resolve and commit, or `git merge --abort`. Then re-check the fork markers on the resolved tree by hand |
| 4 | a gate refused: the carry gate, the counter-label rule, a pin that is not upstream's, a tag not matching the stable pattern, a stale local tag; for `sync-default`: a diverged local mirror, a fork mirror that is not a pure ancestor of upstream, or a GitHub parent that is not the upstream remote |
| 5 | a fork marker was lost. The merge is **staged but not committed** |

- **Carry gate:** every commit on upstream's default branch that `HEAD` carries must be in
  the target, compared by patch (so a release branch's cherry-pick of a main fix counts as the
  same commit). Release-only commits of an earlier tag (version bumps) are not counted: they
  are superseded, not lost.
- **Pin gate:** a pin must be an ancestor of the upstream ref.
- **Stale tags:** `plan` asks upstream for its newest stable tag and warns when the fetched
  one is older; `--apply` refuses on a stale tag. Re-run with `--fetch`.
- **`sync-default` checks** (all before the GitHub hop, so a refusal changes nothing): the local
  default branch is only behind upstream's (never ahead or diverged) and is not the checked-out
  branch; `origin/<default>` is an ancestor of `upstream/<default>` (a pure mirror: a fork's own
  commits make a fast-forward sync impossible, and `--force` is never used); and GitHub's
  recorded parent of the fork is the same repository as the `upstream` remote, compared by
  repository **id** (names change: `rapidsai/cuvs` is now `NVIDIA/cuvs`, same id). If upstream
  moves between GitHub's sync and the local pull, it says so and the mirror is one sync behind.
- **Fork markers:** `--markers a,b` (default `gpu_tuned_`). For each, the line count in the
  merged index must not fall below its count before the merge. Add the strings your fork
  keeps in upstream-owned files (seed list from past incidents: `_wheel_kind`,
  `gb10_build`, `tuning_count`, `gpu_tuned_`). This exists because git has silently dropped
  fork-local code outside the marked conflict region on large merges (flashinfer and vllm,
  2026-09-18). A clean merge is not evidence nothing was lost.

### Settings

CLI flag, or the environment variable (later: keys in each repo's `tuned/repo.env`):

| Flag | Variable | Default |
|---|---|---|
| `--default-branch` | `GPU_TUNED_UPSTREAM_DEFAULT_BRANCH` | `upstream/HEAD`, else asked of the upstream remote |
| `--upstream-ref` | `GPU_TUNED_UPSTREAM_REF` | `upstream/<default-branch>` |
| `--tag-re` | `GPU_TUNED_UPSTREAM_TAG_RE` | `^v[0-9]+\.[0-9]+\.[0-9]+$` |
| `--tag-glob` | `GPU_TUNED_UPSTREAM_TAG_GLOB` | `v*` (used only to choose which tags to fetch; never `--tags`: pytorch has about 12,000 CI tags) |
| `--markers` | `GPU_TUNED_FORK_MARKERS` | `gpu_tuned_` |

Per-repo patterns used above: flash-attention `^v[0-9]+(\.[0-9]+)+(\.post[0-9]+)?$`,
flash-attention-vllm `^v2\.[0-9.]+(\.post[0-9]+)?$`, cuvs/raft `^v[0-9]{2}\.[0-9]{2}\.[0-9]{2}$`,
faiss `^v1\.[0-9]+\.[0-9]+$`; default branch `master` for llama.cpp.

## Manual: rebuilding the tuned branch on a tag (not automated)

For a repo whose carry gate fails and where you decide the release is the right base
(a possible fate of pytorch, flash-attention, flash-attention-vllm). This rewrites
`tuned-builds` history and needs a force-push, so every step that touches a remote needs your
explicit approval, as the 2026-09-22 rewrite did.

1. `plan` shows which main commits the tag lacks. Decide that you can live without them (or
   that the tuned work does not depend on them).
2. Back up: `git branch tuned-builds-backup-<date> tuned-builds`.
3. List our own commits (those no upstream ref or stable tag contains):
   `git rev-list --reverse --no-merges tuned-builds --not --remotes=upstream <the stable tags>`.
4. `git switch -c tuned-builds-new <tag>`, then `git cherry-pick` those commits; resolve
   conflicts; check the fork markers by hand across the whole tree (grep, do not trust "no
   conflict").
5. Build and verify. Only then rename `tuned-builds-new` over `tuned-builds`, and push with
   `--force-with-lease` after approval.

## Prerequisites still open

- **Dirty trees:** pytorch (4 tracked files in `tuned/`) and flash-attention-vllm (a submodule
  pointer) fail preflight. Commit or restore them first.
- **Per-repo settings** are not yet in each repo's `tuned/repo.env`; that is a tracked change
  in ten repos and a separate step.
