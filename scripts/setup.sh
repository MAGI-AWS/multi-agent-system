#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
command -v uv >/dev/null 2>&1 || {
    echo 'Need to install uv first: https://docs.astral.sh/uv/getting-started/installation/' >&2
    exit 1
}

cd -- "$ROOT_DIR"
if [[ ! -d .venv ]]; then
    uv venv --python 3.12 .venv
fi
uv pip install --python .venv/bin/python -r requirements.txt --editable .

echo 'Active virtual enviroment: source .venv/bin/activate'
echo 'Setup done!' 
