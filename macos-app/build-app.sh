#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
SRC="$SCRIPT_DIR/ResetRadar.swift"
OUT_APP="${1:-$HOME/Applications/ResetRadar.app}"
CONTENTS="$OUT_APP/Contents"
MACOS="$CONTENTS/MacOS"
RES="$CONTENTS/Resources"
TMP_DIR=$(mktemp -d)
trap 'rm -rf "$TMP_DIR"' EXIT

if ! command -v swiftc >/dev/null 2>&1; then
  echo "Error: swiftc not found. Install Xcode Command Line Tools: xcode-select --install" >&2
  exit 1
fi

mkdir -p "$MACOS" "$RES" "$TMP_DIR/AppIcon.iconset"

python3 - "$TMP_DIR/icon_512.png" <<'PY'
import math, struct, sys, zlib, pathlib

def write_png(path, w, h, rgba):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw.extend(rgba[y*w*4:(y+1)*w*4])
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    pathlib.Path(path).write_bytes(png)

W = H = 512
buf = bytearray(W * H * 4)
cx = cy = W / 2.0
for y in range(H):
    for x in range(W):
        dx = (x - cx) / (W * 0.44)
        dy = (y - cy) / (H * 0.44)
        sq = abs(dx) ** 4.2 + abs(dy) ** 4.2
        if sq > 1.0:
            continue
        alpha = 255 if sq < 0.96 else int(255 * (1.0 - sq) / 0.04)
        t = y / H
        r, g, b = int(18 + 16 * (1 - t)), int(24 + 22 * (1 - t)), int(42 + 34 * (1 - t))
        dist = math.hypot(x - cx, y - cy) / W
        for ring, strength in ((0.31, 0.30), (0.21, 0.48), (0.11, 0.72)):
            band = abs(dist - ring)
            if band < 0.011:
                wgt = (1.0 - band / 0.011) * strength
                r = int(r * (1 - wgt) + 96 * wgt)
                g = int(g * (1 - wgt) + 195 * wgt)
                b = int(b * (1 - wgt) + 255 * wgt)
        ang = math.atan2(y - cy, x - cx)
        if -1.25 < ang < -0.15 and dist < 0.31:
            wgt = (1.0 - abs(ang + 0.7) / 0.55) * 0.22
            r, g, b = min(255, int(r + 80 * wgt)), min(255, int(g + 180 * wgt)), min(255, int(b + 255 * wgt))
        if dist < 0.068:
            glow = 1.0 - (dist / 0.068) ** 2
            r, g, b = int(r * (1 - glow) + 56 * glow), int(g * (1 - glow) + 220 * glow), int(b * (1 - glow) + 170 * glow)
        adist = math.hypot(x - (cx + W * 0.148), y - (cy - H * 0.148)) / W
        if adist < 0.042:
            glow = 1.0 - (adist / 0.042) ** 2
            r, g, b = int(r * (1 - glow) + 250 * glow), int(g * (1 - glow) + 155 * glow), int(b * (1 - glow) + 60 * glow)
        idx = (y * W + x) * 4
        buf[idx:idx+4] = bytes((r, g, b, alpha))

write_png(sys.argv[1], W, H, buf)
PY

for sz in 16 32 128 256 512; do
  sips -z $sz $sz "$TMP_DIR/icon_512.png" --out "$TMP_DIR/AppIcon.iconset/icon_${sz}x${sz}.png" >/dev/null
  dbl=$((sz * 2))
  if [ "$dbl" -le 512 ]; then
    sips -z $dbl $dbl "$TMP_DIR/icon_512.png" --out "$TMP_DIR/AppIcon.iconset/icon_${sz}x${sz}@2x.png" >/dev/null
  else
    cp "$TMP_DIR/icon_512.png" "$TMP_DIR/AppIcon.iconset/icon_${sz}x${sz}@2x.png"
  fi
done
iconutil -c icns "$TMP_DIR/AppIcon.iconset" -o "$RES/AppIcon.icns"

cat > "$CONTENTS/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key><string>en</string>
  <key>CFBundleDisplayName</key><string>ResetRadar</string>
  <key>CFBundleExecutable</key><string>ResetRadar</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundleIdentifier</key><string>com.resetradar.app</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleName</key><string>ResetRadar</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsLocalNetworking</key><true/>
  </dict>
</dict>
</plist>
PLIST

swiftc -O -parse-as-library -framework AppKit -framework SwiftUI "$SRC" -o "$MACOS/ResetRadar"
codesign --force --deep --sign - "$OUT_APP" >/dev/null 2>&1 || true
echo "Built native macOS app: $OUT_APP"
