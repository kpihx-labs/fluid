#!/usr/bin/env bash
# Thin wrapper → scripts/ops/runner-register.py (canonical).
# Prefer: fluid.sh setup runner   OR   fluid.sh setup   (sole installer).
# Tag ALWAYS = local infras.json identity (never invent a shared pool tag).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
exec python3 "$ROOT/scripts/ops/runner-register.py" register "$@"
