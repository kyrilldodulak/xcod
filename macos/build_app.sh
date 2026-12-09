#!/bin/zsh
# Збирає ~/Applications/Xcod.app, що запускає цей проєкт. Перезапускай після переміщення папки проєкту.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$HOME/Applications/Xcod.app"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# запускач з вшитим шляхом до проєкту
sed "s|__PROJECT_ROOT__|$ROOT|" "$ROOT/macos/launcher.swift" > "$TMP/launcher.swift"
swiftc -O -o "$APP/Contents/MacOS/Xcod" "$TMP/launcher.swift"

# іконка
"$ROOT/.venv/bin/python" "$ROOT/macos/make_icon.py" "$TMP/icon.png"
mkdir -p "$TMP/Xcod.iconset"
for s in 16 32 128 256 512; do
  sips -z $s $s "$TMP/icon.png" --out "$TMP/Xcod.iconset/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) "$TMP/icon.png" --out "$TMP/Xcod.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$TMP/Xcod.iconset" -o "$APP/Contents/Resources/Xcod.icns"
cp "$TMP/icon.png" "$ROOT/macos/icon.png"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Xcod</string>
  <key>CFBundleDisplayName</key><string>Xcod</string>
  <key>CFBundleIdentifier</key><string>com.kirill.xcod</string>
  <key>CFBundleExecutable</key><string>Xcod</string>
  <key>CFBundleIconFile</key><string>Xcod</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>2.0</string>
  <key>CFBundleVersion</key><string>2</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Xcod слухає питання, щоб розпізнати їх і запропонувати відповідь.</string>
</dict></plist>
PLIST

codesign --force --sign - "$APP"
touch "$APP"
echo "Готово: $APP"
