#!/bin/sh
# Packs the kit into a zip for Kit Manager > Install
# (or `operandi.kit.install path:<zip>`).
#
#   ./package.sh [output folder]      default: dist/
#
# The kit is pure Python and Lua, so one zip serves every platform:
# <id>-<version>.zip with kit.toml at its top. Dot files, dist/, tests'
# caches and Python byte code stay out.
set -eu
KIT=$(cd "$(dirname "$0")" && pwd)
OUT=${1:-$KIT/dist}
value() { sed -n "s/^$1 *= *\"\(.*\)\"/\1/p" "$KIT/kit.toml" | head -n 1; }
ID=$(value id); VERSION=$(value version)
[ -n "$ID" ] && [ -n "$VERSION" ] || { echo "kit.toml needs id and version" >&2; exit 1; }
mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
ZIP="$OUT/$ID-$VERSION.zip"
rm -f "$ZIP"
cd "$KIT"
zip -q -r -X "$ZIP" . -x '.*' -x '*/.*' -x 'dist/*' -x '*/__pycache__/*' \
    -x '*.pyc' -x '*.tmp' -x 'package.sh'
echo "Packed $ZIP"
