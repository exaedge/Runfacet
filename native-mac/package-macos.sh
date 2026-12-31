#!/bin/sh
# Build an Apple silicon release ZIP without Developer ID or notarization.
set -eu
if [ "$#" -ne 2 ]; then
    echo "Usage: $0 <CPython 3.13.11 install_only.tar.gz> <existing output directory>" >&2
    exit 2
fi
native_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
repo_dir=$(dirname "$native_dir")
archive=$(CDPATH='' cd -- "$(dirname -- "$1")" && pwd)/$(basename -- "$1")
out=$(CDPATH='' cd -- "$2" && pwd)
test "$(uname -m)" = arm64
expected=835af2197a3d77b515bfe141909e3c715d4b0913beb9af5dd247bbbba0195cdf
test "$(shasum -a 256 "$archive" | awk '{print $1}')" = "$expected"
work=$(mktemp -d "$out/.package.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
tar -xzf "$archive" -C "$work"
python="$work/python"
stdlib="$python/lib/python3.13"
# Runfacet's helpers use the standard library, with no installer or Tk UI.
rm -rf "$python/include" "$python/lib/pkgconfig" "$stdlib"/config-3.13-* \
    "$stdlib"/site-packages/pip "$stdlib"/site-packages/pip-*.dist-info \
    "$stdlib/ensurepip" "$stdlib/idlelib" "$stdlib/tkinter" "$stdlib/turtledemo" \
    "$stdlib/turtle.py" "$stdlib/pydoc.py" "$stdlib/pydoc_data" "$stdlib/doctest.py" \
    "$stdlib/unittest" "$stdlib"/lib-dynload/_tkinter.* \
    "$python/lib/itcl4.3.5" "$python/lib/tcl9" "$python/lib/tcl9.0" \
    "$python/lib/tk9.0" "$python/lib/thread3.0.4" "$python/lib/libtcl9.0.dylib" \
    "$python/lib/libtcl9tk9.0.dylib" "$python/bin/idle3" "$python/bin/idle3.13" \
    "$python/bin/pydoc3" "$python/bin/pydoc3.13" "$python/bin/python3-config" \
    "$python/bin/python3.13-config" "$python/bin/pip" "$python/bin/pip3" "$python/bin/pip3.13"
RUNFACET_CHANNEL=stable sh "$native_dir/build-synthetic-helper.sh" "$python" "$work" onboarding
app="$work/Runfacet.app"
resources="$app/Contents/Resources"
cp "$repo_dir/LICENSE" "$repo_dir/NOTICE" "$repo_dir/SBOM.cdx.json" "$resources/"
cp -R "$native_dir/python-runtime-licenses" "$resources/"
# Embedded upstream Mach-O files already carry link-time ad hoc signatures.
codesign --force --sign - "$app"
codesign --verify --deep --strict "$app"
# Check the signed executable, including Swift source references and Mach-O debug paths.
"$python/bin/python3.13" -I -B - "$app/Contents/MacOS/Runfacet" "$repo_dir" "$work" <<'PYTHON'
import os
from pathlib import Path
import sys

binary = Path(sys.argv[1]).read_bytes()
for prefix in ("/Users/", "/private/var/folders/", *sys.argv[2:]):
    if os.fsencode(prefix) in binary:
        raise SystemExit("Refusing to package a binary with a local build path.")
PYTHON
version=$(/usr/bin/plutil -extract CFBundleShortVersionString raw "$app/Contents/Info.plist")
zip="Runfacet-$version-macos-arm64.zip"
test ! -e "$out/$zip" && test ! -e "$out/$zip.sha256"
/usr/bin/ditto -c -k --norsrc --noextattr --keepParent "$app" "$work/$zip"
mv "$work/$zip" "$out/$zip"
(cd "$out" && shasum -a 256 "$zip" > "$zip.sha256")
printf '%s\n' "$out/$zip"
