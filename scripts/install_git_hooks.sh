#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
HOOKS_DIR="${PROJECT_DIR}/.git/hooks"

mkdir -p "${HOOKS_DIR}"

cat > "${HOOKS_DIR}/pre-commit" <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail
REPO_ROOT="$(git rev-parse --show-toplevel)"
PY_BIN="${REPO_ROOT}/.venv/bin/python"
if [[ ! -x "${PY_BIN}" ]]; then
    PY_BIN="python3"
fi
exec "${PY_BIN}" "${REPO_ROOT}/scripts/privacy_guard.py"
HOOK

cat > "${HOOKS_DIR}/pre-push" <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail
REPO_ROOT="$(git rev-parse --show-toplevel)"
PY_BIN="${REPO_ROOT}/.venv/bin/python"
if [[ ! -x "${PY_BIN}" ]]; then
    PY_BIN="python3"
fi
exec "${PY_BIN}" "${REPO_ROOT}/scripts/privacy_guard.py" --all
HOOK

chmod +x "${HOOKS_DIR}/pre-commit" "${HOOKS_DIR}/pre-push" "${PROJECT_DIR}/scripts/privacy_guard.py"
echo "Installed portable local Git privacy hooks: pre-commit (staged) & pre-push (all tracked files)."
