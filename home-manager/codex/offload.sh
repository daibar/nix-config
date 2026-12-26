#!/usr/bin/env bash
# Source-tree entry point. The installed wrapper uses the Nix store path.
exec python3 -I "$(dirname "${BASH_SOURCE[0]}")/offload.py" "$@"
