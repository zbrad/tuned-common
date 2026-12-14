#!/bin/bash
# Tests for gpu_tuned_setup_build_venv and gpu_tuned_check_venv_setuptools (tuned-common.sh) on throwaway venvs.
# NEEDS THE NETWORK (PyPI). Usage: bash tests/test_build_venv.sh   (exit 0 = all pass)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../tuned-common.sh
GPU_TUNED_NO_ERR_TRAP=1 source "${HERE}/../tuned-common.sh"
PASS=0; FAIL=0
W="$(mktemp -d)"; trap 'rm -rf "${W}"' EXIT

ok() { PASS=$((PASS + 1)); echo "ok:   $1"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL: $1"; [[ -z "${2:-}" ]] || sed 's/^/        /' <<< "$2" | head -8; }
ver() { "$1/bin/python" -c 'import setuptools; print(setuptools.__version__)' 2>/dev/null; }
# in_subshell <cmd...>: run in a subshell so the venv activation does not leak into the next case.
in_subshell() { ( "$@" ) 2>&1; }

# 1. a fresh venv comes out activated, with setuptools at the minimum
V1="${W}/fresh"; mkdir -p "${W}/repo1"
out="$(in_subshell bash -c 'GPU_TUNED_NO_ERR_TRAP=1 source "$1"; gpu_tuned_setup_build_venv "$2" "$3" && which python3 && echo "VIRTUAL_ENV=${VIRTUAL_ENV}"' _ "${HERE}/../tuned-common.sh" "${V1}" "${W}/repo1")"; rc=$?
[[ ${rc} -eq 0 && "${out}" == *"${V1}/bin/python3"* && "${out}" == *"VIRTUAL_ENV=${V1}"* ]] && ok "a fresh venv is created and activated" || bad "fresh venv (rc=${rc})" "${out}"
printf '%s\n%s\n' "${GPU_TUNED_SETUPTOOLS_MIN}" "$(ver "${V1}")" | sort -V -C && ok "the fresh venv has setuptools $(ver "${V1}") (minimum ${GPU_TUNED_SETUPTOOLS_MIN})" || bad "fresh venv setuptools is $(ver "${V1}")"

# 2. a reused venv with an old setuptools is upgraded
"${V1}/bin/python" -m pip install --quiet --disable-pip-version-check "setuptools==80.10.2" || { echo "cannot downgrade the test venv" >&2; exit 1; }
out="$(gpu_tuned_check_venv_setuptools "${V1}" 2>&1)"; rc=$?
[[ ${rc} -ne 0 && "${out}" == *"older than the minimum"* ]] && ok "the package gate fails a venv with setuptools 80.10.2" || bad "gate on old setuptools (rc=${rc})" "${out}"
out="$(in_subshell bash -c 'GPU_TUNED_NO_ERR_TRAP=1 source "$1"; gpu_tuned_setup_build_venv "$2" "$3"' _ "${HERE}/../tuned-common.sh" "${V1}" "${W}/repo1")"; rc=$?
[[ ${rc} -eq 0 && "$(ver "${V1}")" != "80.10.2" ]] && ok "a reused venv is upgraded past 80.10.2 (now $(ver "${V1}"))" || bad "reused venv upgrade (rc=${rc})" "${out}"
out="$(gpu_tuned_check_venv_setuptools "${V1}" 2>&1)"; rc=$?
[[ ${rc} -eq 0 && "${out}" == "build venv setuptools "* ]] && ok "the package gate passes after the upgrade" || bad "gate after upgrade (rc=${rc})" "${out}"

# 3. the gate fails when there is no venv, and when setuptools is missing
out="$(gpu_tuned_check_venv_setuptools "${W}/none" 2>&1)"; rc=$?
[[ ${rc} -ne 0 && "${out}" == *"no build venv python"* ]] && ok "the package gate fails when there is no venv" || bad "gate with no venv (rc=${rc})" "${out}"
python3 -m venv --without-pip "${W}/nopip"
out="$(gpu_tuned_check_venv_setuptools "${W}/nopip" 2>&1)"; rc=$?
[[ ${rc} -ne 0 && "${out}" == *"no importable setuptools"* ]] && ok "the package gate fails a venv without setuptools" || bad "gate with no setuptools (rc=${rc})" "${out}"

# 4. GPU_TUNED_CLEAN_VENV=1 removes a marker file in the venv
touch "${V1}/MARKER"
out="$(in_subshell bash -c 'GPU_TUNED_NO_ERR_TRAP=1 source "$1"; GPU_TUNED_CLEAN_VENV=1 gpu_tuned_setup_build_venv "$2" "$3"' _ "${HERE}/../tuned-common.sh" "${V1}" "${W}/repo1")"; rc=$?
[[ ${rc} -eq 0 && ! -e "${V1}/MARKER" && "${out}" == *"removing ${V1}"* ]] && ok "GPU_TUNED_CLEAN_VENV=1 rebuilds the venv" || bad "clean venv (rc=${rc})" "${out}"

# 4b. GPU_TUNED_CLEAN_VENV=1 while that venv is first on PATH (activated, and its python3 already run): the venv is
# made by the next Python on PATH, not by the one just removed
out="$(in_subshell env PATH="${V1}/bin:${PATH}" bash -c 'GPU_TUNED_NO_ERR_TRAP=1 source "$1"; python3 -c pass; GPU_TUNED_CLEAN_VENV=1 gpu_tuned_setup_build_venv "$2" "$3"' _ "${HERE}/../tuned-common.sh" "${V1}" "${W}/repo1")"; rc=$?
[[ ${rc} -eq 0 && -x "${V1}/bin/python" ]] && ok "GPU_TUNED_CLEAN_VENV=1 works with the venv first on PATH" || bad "clean venv while on PATH (rc=${rc})" "${out}"

# 5. a venv copied from another path is refused (pip's shebang points elsewhere)
cp -a "${V1}" "${W}/copied" 2>/dev/null
out="$(in_subshell bash -c 'GPU_TUNED_NO_ERR_TRAP=1 source "$1"; gpu_tuned_setup_build_venv "$2" "$3"' _ "${HERE}/../tuned-common.sh" "${W}/copied" "${W}/repo1")"; rc=$?
[[ ${rc} -ne 0 ]] && ok "a venv copied from another path is refused" || bad "copied venv accepted" "${out}"

# 6. python3 first on PATH that does not run (or is too old): the venv comes from the python3.14 the resolver finds
mkdir -p "${W}/oldbin"; printf '#!/bin/sh\nexit 1\n' > "${W}/oldbin/python3"; chmod +x "${W}/oldbin/python3"
if command -v python3.14 >/dev/null; then
    out="$(in_subshell env PATH="${W}/oldbin:${PATH}" bash -c 'GPU_TUNED_NO_ERR_TRAP=1 source "$1"; gpu_tuned_setup_build_venv "$2" "$3"' _ "${HERE}/../tuned-common.sh" "${W}/shimmed" "${W}/repo1")"; rc=$?
    [[ ${rc} -eq 0 ]] && _gpu_tuned_py_ok "${W}/shimmed/bin/python" && ok "a broken python3 first on PATH is passed over for python3.14" || bad "venv with a broken python3 first (rc=${rc})" "${out}"
else
    echo "skip: no python3.14 on PATH for the broken-python3 case"
fi

# 7. a reused venv made by an older Python is refused before it is activated
if command -v python3.12 >/dev/null; then
    python3.12 -m venv "${W}/old312"
    out="$(in_subshell bash -c 'GPU_TUNED_NO_ERR_TRAP=1 source "$1"; gpu_tuned_setup_build_venv "$2" "$3" && echo "VIRTUAL_ENV=${VIRTUAL_ENV:-}"' _ "${HERE}/../tuned-common.sh" "${W}/old312" "${W}/repo1")"; rc=$?
    [[ ${rc} -ne 0 && "${out}" == *"runs Python 3.12"*"older than ${_GPU_TUNED_PY_MIN}"* && "${out}" != *VIRTUAL_ENV=* ]] && ok "a reused Python 3.12 venv is refused" || bad "old venv reuse (rc=${rc})" "${out}"
else
    echo "skip: no python3.12 to make an old venv with"
fi

echo "${PASS} passed, ${FAIL} failed"
[[ ${FAIL} -eq 0 ]]
