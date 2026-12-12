#!/usr/bin/env bash
# Compat shim — canonical entry is scripts/cli/fluid.sh
exec "$(cd "$(dirname "$0")" && pwd)/cli/fluid.sh" "$@"
