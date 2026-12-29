#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="Rivo.app"
INSTALL_DIR="${1:-/Applications}"
APP_BUNDLE="${INSTALL_DIR}/${APP_NAME}"
CONTENTS_DIR="${APP_BUNDLE}/Contents"
MACOS_DIR="${CONTENTS_DIR}/MacOS"

echo "Installing ${APP_NAME} v2.0 to ${APP_BUNDLE}..."
mkdir -p "${MACOS_DIR}"

# Pre-compile native macOS Speech helper directly into the app bundle so
# Microphone and Speech Recognition permissions attach cleanly to Rivo.app.
SPEECH_SRC="${PROJECT_DIR}/app/voice/macos_speech.swift"
SPEECH_BIN="${MACOS_DIR}/rivo-speech"
if [[ -f "${SPEECH_SRC}" ]]; then
    echo "Compiling native macOS speech helper into ${SPEECH_BIN}..."
    swiftc -O "${SPEECH_SRC}" -o "${SPEECH_BIN}" \
        -framework AVFoundation -framework Speech -framework Foundation
fi

# Pre-compile native macOS computer-use helper (AX, CGEvent, Vision OCR) so
# Accessibility and Screen Recording permissions attach cleanly to Rivo.app.
COMPUTER_SRC="${PROJECT_DIR}/app/computer/native/rivo_computer.swift"
COMPUTER_BIN="${MACOS_DIR}/rivo-computer"
if [[ -f "${COMPUTER_SRC}" ]]; then
    echo "Compiling native macOS computer-use helper into ${COMPUTER_BIN}..."
    swiftc -O "${COMPUTER_SRC}" -o "${COMPUTER_BIN}" \
        -framework AppKit -framework ApplicationServices -framework Vision
fi

cat > "${CONTENTS_DIR}/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>Rivo</string>
    <key>CFBundleDisplayName</key>
    <string>Rivo</string>
    <key>CFBundleIdentifier</key>
    <string>com.khalid.rivo</string>
    <key>CFBundleVersion</key>
    <string>2.0.0</string>
    <key>CFBundleShortVersionString</key>
    <string>2.0.0</string>
    <key>CFBundleExecutable</key>
    <string>Rivo</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSAppleEventsUsageDescription</key>
    <string>Rivo needs Automation access to inspect active apps and send notifications when approved.</string>
    <key>NSLocationUsageDescription</key>
    <string>Rivo needs Location access on macOS to read Wi-Fi network SSIDs when requested.</string>
    <key>NSMicrophoneUsageDescription</key>
    <string>Rivo v2 needs Microphone access for real-time on-device voice control.</string>
    <key>NSSpeechRecognitionUsageDescription</key>
    <string>Rivo v2 uses Apple on-device Speech Recognition to transcribe your voice commands locally.</string>
    <key>NSScreenCaptureUsageDescription</key>
    <string>Rivo needs Screen Recording access to capture workspace screenshots when requested.</string>
</dict>
</plist>
PLIST

cat > "${MACOS_DIR}/Rivo" <<LAUNCHER
#!/usr/bin/env bash
set -euo pipefail
export RIVO_SPEECH_BIN="${SPEECH_BIN}"
export RIVO_COMPUTER_BIN="${COMPUTER_BIN}"
cd "${PROJECT_DIR}"
exec "${PROJECT_DIR}/.venv/bin/python" -m app.main --ui
LAUNCHER

chmod +x "${MACOS_DIR}/Rivo"
echo "Installed: ${APP_BUNDLE}"
