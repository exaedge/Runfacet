#!/bin/sh
set -eu

if [ "$#" -ne 2 ] && [ "$#" -ne 3 ]; then
    echo "Usage: sh $0 <standalone-python-3.13.11-directory> <existing-output-directory> [synthetic|read-only|collection|onboarding|onboarding-test]" >&2
    exit 2
fi

native_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
repo_dir=$(dirname "$native_dir")
python_dir=$(CDPATH='' cd -- "$1" && pwd)
out_dir=$(CDPATH='' cd -- "$2" && pwd)
mode=${3:-synthetic}
default_channel=internal
case "$mode" in
    synthetic)
        app="$out_dir/Runfacet Synthetic.app"
        display_name="Runfacet Synthetic"
        default_channel=test
        ;;
    read-only)
        app="$out_dir/Runfacet Read Only.app"
        display_name="Runfacet Read Only"
        ;;
    collection)
        app="$out_dir/Runfacet Local.app"
        display_name="Runfacet Local"
        ;;
    onboarding|onboarding-test)
        app="$out_dir/Runfacet.app"
        display_name="Runfacet"
        if [ "$mode" = onboarding-test ]; then default_channel=test; fi
        ;;
    *) echo "Unsupported build mode" >&2; exit 2 ;;
esac

test -x "$python_dir/bin/python3.13"
test -f "$python_dir/lib/python3.13/LICENSE.txt"
test -f "$python_dir/lib/libpython3.13.dylib"
test "$("$python_dir/bin/python3.13" -I -B -c 'import sys; print(sys.version.split()[0])')" = 3.13.11
test ! -e "$app" && test ! -L "$app"
scratch="$out_dir/swift-build"
swift build --package-path "$native_dir" --scratch-path "$scratch" -c release --product AgentUsageInsightsMenuBar >&2
bin=$(swift build --package-path "$native_dir" --scratch-path "$scratch" -c release --show-bin-path)

stage=$(mktemp -d "$out_dir/.synthetic-app.XXXXXX")
trap 'rm -rf -- "$stage"' EXIT
helper="$stage/Contents/Resources/SyntheticHelper"
mkdir -p "$stage/Contents/MacOS" "$helper/agent_usage_insights"
cp "$bin/AgentUsageInsightsMenuBar" "$stage/Contents/MacOS/Runfacet"
cp "$native_dir/synthetic_helper.py" "$native_dir/read_only_helper.py" "$native_dir/full_read_only_helper.py" "$native_dir/collection_helper.py" "$native_dir/managed_hook.py" "$helper/"
cp "$native_dir/THIRD_PARTY_NOTICES.md" "$stage/Contents/Resources/"
cp "$repo_dir/THIRD_PARTY_NOTICES.md" "$stage/Contents/Resources/ProductThirdPartyNotices.md"
cp "$native_dir/assets/exaedge_logo_white.svg" "$stage/Contents/Resources/"
cp -R "$native_dir/localizations/"*.lproj "$stage/Contents/Resources/"
for module in __init__.py adapter.py conversation_health.py pricing.py pricing-catalog.json service.py store.py recent.py token_cache.py hook_capture.py hook_usage.py effort_telemetry.py; do
    cp "$repo_dir/src/agent_usage_insights/$module" "$helper/agent_usage_insights/"
done
/usr/bin/ditto "$python_dir" "$helper/python"
cat > "$stage/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key><string>en</string>
    <key>CFBundleExecutable</key><string>Runfacet</string>
    <key>CFBundleIdentifier</key><string>ai.exaedge.agentusageinsights.synthetic-helper</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>LSMinimumSystemVersion</key><string>15.0</string>
    <key>LSUIElement</key><true/>
    <key>AUISyntheticHelper</key><true/>
</dict>
</plist>
EOF
macos_sdk_version=$(xcrun --sdk macosx --show-sdk-version)
if [ "${macos_sdk_version%%.*}" -ge 26 ]; then
    icon_info="$stage/icon-info.plist"
    minimum_macos=$(/usr/bin/plutil -extract LSMinimumSystemVersion raw "$stage/Contents/Info.plist")
    xcrun actool "$native_dir/assets/Runfacet.icon" --compile "$stage/Contents/Resources" \
        --app-icon Runfacet --output-partial-info-plist "$icon_info" \
        --target-device mac --minimum-deployment-target "$minimum_macos" --platform macosx \
        --enable-on-demand-resources NO >&2
    test -s "$stage/Contents/Resources/Assets.car"
    test -s "$stage/Contents/Resources/Runfacet.icns"
    /usr/libexec/PlistBuddy -c "Merge \"$icon_info\"" "$stage/Contents/Info.plist"
    rm "$icon_info"
else
    iconset="$stage/Runfacet.iconset"
    mkdir "$iconset"
    swiftc "$native_dir/Sources/AgentUsageInsightsMenuBar/RunfacetBrand.swift" \
        "$native_dir/render-runfacet-icon.swift" -o "$stage/render-runfacet-icon"
    "$stage/render-runfacet-icon" "$iconset"
    /usr/bin/iconutil -c icns "$iconset" -o "$stage/Contents/Resources/Runfacet.icns"
    /usr/libexec/PlistBuddy -c "Add :CFBundleIconFile string Runfacet.icns" "$stage/Contents/Info.plist"
    rm -r "$iconset"
    rm "$stage/render-runfacet-icon"
fi
/usr/libexec/PlistBuddy -c "Add :CFBundleName string $display_name" "$stage/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string $display_name" "$stage/Contents/Info.plist"
"$python_dir/bin/python3.13" -I -B "$repo_dir/scripts/build-info.py" --plist "$stage/Contents/Info.plist" --default-channel "$default_channel"
if [ "$mode" = read-only ]; then
    /usr/libexec/PlistBuddy -c 'Set :CFBundleIdentifier ai.exaedge.agentusageinsights.read-only-helper' "$stage/Contents/Info.plist"
    /usr/libexec/PlistBuddy -c 'Set :AUISyntheticHelper false' "$stage/Contents/Info.plist"
    /usr/libexec/PlistBuddy -c 'Add :AUIReadOnlyHelper bool true' "$stage/Contents/Info.plist"
fi
if [ "$mode" = collection ]; then
    /usr/libexec/PlistBuddy -c 'Set :CFBundleIdentifier ai.exaedge.agentusageinsights.collection-helper' "$stage/Contents/Info.plist"
    /usr/libexec/PlistBuddy -c 'Set :AUISyntheticHelper false' "$stage/Contents/Info.plist"
    /usr/libexec/PlistBuddy -c 'Add :AUICollectionHelper bool true' "$stage/Contents/Info.plist"
fi
if [ "$mode" = onboarding ] || [ "$mode" = onboarding-test ]; then
    identifier=ai.exaedge.runfacet
    if [ "$mode" = onboarding-test ]; then
        identifier=ai.exaedge.runfacet.onboarding-test
        /usr/libexec/PlistBuddy -c 'Add :AUIManagedHookTest bool true' "$stage/Contents/Info.plist"
    fi
    /usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier $identifier" "$stage/Contents/Info.plist"
    /usr/libexec/PlistBuddy -c 'Set :AUISyntheticHelper false' "$stage/Contents/Info.plist"
    /usr/libexec/PlistBuddy -c 'Add :AUIReadOnlyHelper bool true' "$stage/Contents/Info.plist"
    /usr/libexec/PlistBuddy -c 'Add :AUIManagedHook bool true' "$stage/Contents/Info.plist"
    "$python_dir/bin/python3.13" -I -B - "$stage/Contents/Info.plist" <<'PYTHON'
import os
import plistlib
import sys
from urllib.parse import urlsplit

url = os.environ.get("RUNFACET_RELEASE_NOTES_URL")
if url:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise SystemExit("RUNFACET_RELEASE_NOTES_URL must be an HTTPS distribution URL")
    path = sys.argv[1]
    with open(path, "rb") as stream:
        values = plistlib.load(stream)
    values["RunfacetReleaseNotesURL"] = url
    with open(path, "wb") as stream:
        plistlib.dump(values, stream)
PYTHON
fi
if [ "$mode" = read-only ] || [ "$mode" = onboarding ]; then
    mkdir -p "$stage/Contents/Library/LaunchAgents"
    # Keep the existing v4 LaunchAgent's BundleProgram path available after updates.
    ln -s Runfacet "$stage/Contents/MacOS/AgentUsageInsightsMenuBar"
    cp "$native_dir/ai.exaedge.runfacet.usage-limit-history.v4.plist" "$stage/Contents/Library/LaunchAgents/"
fi
plutil -lint "$stage/Contents/Info.plist" >&2
test ! -e "$app" && test ! -L "$app"
mv "$stage" "$app"
printf '%s\n' "$app"
