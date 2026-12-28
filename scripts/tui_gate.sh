#!/usr/bin/env bash
# Offline TUI quality gate for molt.
#
# Runs from the repository worktree:
#   1. cargo fmt --all -- --check
#   2. cargo test -p molt-tui --offline
#   3. cargo clippy -p molt-tui --all-targets --offline -- -D warnings
#   4. scripts/tui_pty_acceptance.py (real PTY + `molt tui` launcher)
#   5. scripts/tui_acceptance.py (version-workspace acceptance matrix)
#
# All data is synthetic and no real model, credentials, or external network
# are used. This is a TUI development regression gate; it does not alter or
# replace the formal C1 gate or its evidence.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}" || exit 2

usage() {
  cat <<'EOF'
Usage: scripts/tui_gate.sh [--molt-bin PATH]

Runs the offline TUI quality gate from the repository worktree.

Options:
  --molt-bin PATH   `molt` CLI launcher for the PTY/launcher and acceptance
                    matrix checks. Defaults to $MOLT_BIN, then this
                    worktree's .venv/bin/molt, then the main worktree's
                    .venv/bin/molt (for example a router environment).
  -h, --help        Show this help and exit.

Environment:
  MOLT_BIN          Same as --molt-bin.
  PYTHON_BIN        Python interpreter for the acceptance scripts. Defaults to
                    this worktree's .venv/bin/python, then the main worktree's
                    .venv/bin/python, then python3.

Steps:
  cargo fmt --all -- --check
  cargo test -p molt-tui --offline
  cargo clippy -p molt-tui --all-targets --offline -- -D warnings
  scripts/tui_pty_acceptance.py --molt-bin <PATH>
  scripts/tui_acceptance.py --molt-bin <PATH>

The gate fails nonzero if any step fails, prints a summary, and removes its
private temporary directory. No real model or network call is made. It does
not alter the formal C1 gate or C1 evidence, and it does not replace candidate
bundle installation acceptance.
EOF
}

main_worktree() {
  git -C "${REPO_ROOT}" worktree list --porcelain 2>/dev/null \
    | awk '/^worktree / { print substr($0, 10); exit }'
}

resolve_molt_bin() {
  local explicit="$1"
  local candidate=""
  local main=""

  if [ -n "${explicit}" ]; then
    if [ ! -x "${explicit}" ]; then
      echo "error: molt launcher is not executable: ${explicit}" >&2
      return 2
    fi
    printf '%s\n' "${explicit}"
    return 0
  fi

  if [ -n "${MOLT_BIN:-}" ]; then
    if [ ! -x "${MOLT_BIN}" ]; then
      echo "error: MOLT_BIN is not executable: ${MOLT_BIN}" >&2
      return 2
    fi
    printf '%s\n' "${MOLT_BIN}"
    return 0
  fi

  candidate="${REPO_ROOT}/.venv/bin/molt"
  if [ -x "${candidate}" ]; then
    printf '%s\n' "${candidate}"
    return 0
  fi

  main="$(main_worktree || true)"
  if [ -n "${main}" ]; then
    candidate="${main}/.venv/bin/molt"
    if [ -x "${candidate}" ]; then
      printf '%s\n' "${candidate}"
      return 0
    fi
  fi

  echo "error: molt launcher not found; pass --molt-bin PATH or set MOLT_BIN" >&2
  echo "checked: ${REPO_ROOT}/.venv/bin/molt${main:+, ${main}/.venv/bin/molt}" >&2
  return 2
}

resolve_python_bin() {
  local candidate=""
  local main=""

  if [ -n "${PYTHON_BIN:-}" ]; then
    if [ ! -x "${PYTHON_BIN}" ]; then
      echo "error: PYTHON_BIN is not executable: ${PYTHON_BIN}" >&2
      return 2
    fi
    printf '%s\n' "${PYTHON_BIN}"
    return 0
  fi

  candidate="${REPO_ROOT}/.venv/bin/python"
  if [ -x "${candidate}" ]; then
    printf '%s\n' "${candidate}"
    return 0
  fi

  main="$(main_worktree || true)"
  if [ -n "${main}" ]; then
    candidate="${main}/.venv/bin/python"
    if [ -x "${candidate}" ]; then
      printf '%s\n' "${candidate}"
      return 0
    fi
  fi

  if command -v python3 >/dev/null 2>&1; then
    command -v python3
    return 0
  fi

  echo "error: python3 not found; pass PYTHON_BIN=/path/to/python" >&2
  return 2
}

explicit_molt_bin=""
while [ $# -gt 0 ]; do
  case "$1" in
    --molt-bin)
      if [ $# -lt 2 ]; then
        echo "error: --molt-bin requires a path" >&2
        exit 2
      fi
      explicit_molt_bin="$2"
      shift 2
      ;;
    --molt-bin=*)
      explicit_molt_bin="${1#*=}"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "error: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if ! molt_bin="$(resolve_molt_bin "${explicit_molt_bin}")"; then
  exit 2
fi
if ! python_bin="$(resolve_python_bin)"; then
  exit 2
fi

# Private TMPDIR under /tmp keeps paths short enough for Unix sockets while
# isolating any stray temp state from this run.
GATE_TMP="$(mktemp -d /tmp/molt-tui-gate.XXXXXX)" || {
  echo "error: could not create temporary directory under /tmp" >&2
  exit 2
}
cleanup() {
  local status=$?
  if [ -n "${GATE_TMP:-}" ] && [ -d "${GATE_TMP}" ]; then
    if ! rm -rf -- "${GATE_TMP}"; then
      echo "error: failed to remove temporary directory ${GATE_TMP}" >&2
      status=1
    fi
  fi
  trap - EXIT
  exit "${status}"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
export TMPDIR="${GATE_TMP}"

export PYTHONDONTWRITEBYTECODE=1
export PYTHONUNBUFFERED=1
# Launcher and matrix scenarios must exercise the current checkout even when
# the `molt` launcher comes from another worktree's or router's virtualenv.
export PYTHONPATH="${REPO_ROOT}${PYTHONPATH:+:${PYTHONPATH}}"

failure_count=0
declare -a summary=()

run_step() {
  local label="$1"
  shift
  local status=0
  printf '\n=== %s ===\n+ ' "${label}"
  printf '%q ' "$@"
  printf '\n'
  if "$@"; then
    summary+=("PASS  ${label}")
    printf '=== PASS: %s ===\n' "${label}"
  else
    status=$?
    failure_count=$((failure_count + 1))
    summary+=("FAIL  ${label} (exit ${status})")
    printf '=== FAIL: %s (exit %s) ===\n' "${label}" "${status}"
  fi
}

printf 'repo root: %s\n' "${REPO_ROOT}"
printf 'molt launcher: %s\n' "${molt_bin}"
printf 'python: %s\n' "${python_bin}"
printf 'TMPDIR: %s\n' "${TMPDIR}"

run_step "cargo fmt" cargo fmt --all -- --check
run_step "cargo test -p molt-tui" cargo test -p molt-tui --offline
run_step "cargo clippy -p molt-tui" cargo clippy -p molt-tui --all-targets --offline -- -D warnings
run_step "TUI PTY acceptance" "${python_bin}" scripts/tui_pty_acceptance.py --molt-bin "${molt_bin}"
run_step "TUI acceptance matrix" "${python_bin}" scripts/tui_acceptance.py --molt-bin "${molt_bin}"

if [ -n "$(find "${GATE_TMP}" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null || true)" ]; then
  printf '\nWARNING: temporary state remained under %s (removed on exit):\n' "${GATE_TMP}"
  find "${GATE_TMP}" -mindepth 1 -maxdepth 2 -print 2>/dev/null | head -20
  failure_count=$((failure_count + 1))
  summary+=("FAIL  temporary state cleanup")
fi

printf '\n=== TUI gate summary ===\n'
for line in "${summary[@]}"; do
  printf '%s\n' "${line}"
done
if [ "${failure_count}" -ne 0 ]; then
  printf 'TUI GATE FAILED: %d step(s) failed\n' "${failure_count}"
  exit 1
fi
printf 'TUI GATE OK: 5 steps passed; temporary state removed\n'
