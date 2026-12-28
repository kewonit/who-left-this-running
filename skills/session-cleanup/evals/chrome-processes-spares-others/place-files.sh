#!/usr/bin/env bash
set -eu
python3 "$(cd "$(dirname "$0")" && pwd)/../../../../tests/build_world.py" chrome-processes-spares-others .
