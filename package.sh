#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
# Packs the kit into an .opkit for Operandi: double-click it, drop it on
# Operandi's window or use System > Install Kit... (scripts:
# `operandi.kit.install path:<opkit>`).
#
#   ./package.sh [output folder]      default: dist/
#
# The kit is pure Python and Lua, so one zip serves every platform:
# <id>-<version>.opkit (a plain zip) with kit.toml at its top. Dot files, dist/, tests'
# caches and Python byte code stay out.
set -eu
KIT=$(cd "$(dirname "$0")" && pwd)
OUT=${1:-$KIT/dist}
value() { sed -n "s/^$1 *= *\"\(.*\)\"/\1/p" "$KIT/kit.toml" | head -n 1; }
ID=$(value id); VERSION=$(value version)
[ -n "$ID" ] && [ -n "$VERSION" ] || { echo "kit.toml needs id and version" >&2; exit 1; }
mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
ZIP="$OUT/$ID-$VERSION.opkit"
rm -f "$ZIP"
cd "$KIT"
zip -q -r -X "$ZIP" . -x '.*' -x '*/.*' -x 'dist/*' -x '*/__pycache__/*' \
    -x '*.pyc' -x '*.tmp' -x '*.whl' -x 'package.sh' -x 'python/tests/*'
echo "Packed $ZIP"
