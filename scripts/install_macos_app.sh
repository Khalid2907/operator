#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="Rivo.app"
INSTALL_DIR="${1:-/Applications}"
APP_BUNDLE="${INSTALL_DIR}/${APP_NAME}"
CONTENTS_DIR="${APP_BUNDLE}/Contents"
MACOS_DIR="${CONTENTS_DIR}/MacOS"
RESOURCES_DIR="${CONTENTS_DIR}/Resources"
ENTITLEMENTS="${PROJECT_DIR}/native/macos/Rivo.entitlements"

echo "Installing ${APP_NAME} v2.1 to ${APP_BUNDLE}..."
mkdir -p "${MACOS_DIR}" "${RESOURCES_DIR}"

# 0. Build & embed native macOS .icns application icon (Dock, Finder, Spotlight, System Settings)
ICNS_SRC="${PROJECT_DIR}/assets/brand/Rivo.icns"
if [[ ! -f "${ICNS_SRC}" && -x "${PROJECT_DIR}/.venv/bin/python" && -f "${PROJECT_DIR}/scripts/macos/build_app_icon.py" ]]; then
    echo "Generating macOS Rivo.icns from vector brand mark..."
    "${PROJECT_DIR}/.venv/bin/python" "${PROJECT_DIR}/scripts/macos/build_app_icon.py" || true
fi
if [[ -f "${ICNS_SRC}" ]]; then
    cp "${ICNS_SRC}" "${RESOURCES_DIR}/Rivo.icns"
fi

# 1. Compile native macOS Speech helper into app bundle
SPEECH_SRC="${PROJECT_DIR}/native/macos/macos_speech.swift"
SPEECH_BIN="${MACOS_DIR}/rivo-speech"
if [[ -f "${SPEECH_SRC}" ]]; then
    echo "Compiling native macOS speech helper into ${SPEECH_BIN}..."
    swiftc -O "${SPEECH_SRC}" -o "${SPEECH_BIN}" \
        -framework AVFoundation -framework AudioToolbox -framework CoreAudio -framework Speech -framework Foundation
fi

# 2. Compile native macOS computer-use helper (AX, CGEvent, Vision OCR, Carbon TIS) into app bundle
COMPUTER_SRC="${PROJECT_DIR}/native/macos/rivo_computer.swift"
COMPUTER_BIN="${MACOS_DIR}/rivo-computer"
if [[ -f "${COMPUTER_SRC}" ]]; then
    echo "Compiling native macOS computer-use helper into ${COMPUTER_BIN}..."
    swiftc -O "${COMPUTER_SRC}" -o "${COMPUTER_BIN}" \
        -framework AppKit -framework ApplicationServices -framework Vision -framework Carbon
fi

# 3. Compile native Mach-O launcher binary so macOS TCC properly attributes
#    Accessibility, Screen Recording, Microphone & Speech permissions to Rivo.app
LAUNCHER_SRC="${PROJECT_DIR}/native/macos/macos_launcher.swift"
LAUNCHER_BIN="${MACOS_DIR}/Rivo"
echo "Compiling native Mach-O launcher into ${LAUNCHER_BIN}..."
swiftc -O "${LAUNCHER_SRC}" -o "${LAUNCHER_BIN}" -framework Foundation

# XML-escape PROJECT_DIR (e.g. paths containing '&' like 'AI & Automation') for Info.plist
PROJECT_DIR_XML="${PROJECT_DIR//&/&amp;}"
PROJECT_DIR_XML="${PROJECT_DIR_XML//</&lt;}"
PROJECT_DIR_XML="${PROJECT_DIR_XML//>/&gt;}"

cat > "${CONTENTS_DIR}/Info.plist" <<PLIST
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
    <string>2.1.0</string>
    <key>CFBundleShortVersionString</key>
    <string>2.1.0</string>
    <key>CFBundleExecutable</key>
    <string>Rivo</string>
    <key>CFBundleIconFile</key>
    <string>Rivo</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>RivoProjectDir</key>
    <string>${PROJECT_DIR_XML}</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSAppleEventsUsageDescription</key>
    <string>Rivo needs Automation access to inspect active apps, open browser tabs, and control desktop apps when requested.</string>
    <key>NSLocationUsageDescription</key>
    <string>Rivo needs Location access on macOS to read Wi-Fi network SSIDs when requested.</string>
    <key>NSMicrophoneUsageDescription</key>
    <string>Rivo needs Microphone access for real-time on-device voice control.</string>
    <key>NSSpeechRecognitionUsageDescription</key>
    <string>Rivo uses Apple on-device Speech Recognition to transcribe your voice commands locally.</string>
    <key>NSScreenCaptureUsageDescription</key>
    <string>Rivo needs Screen Recording access to see your screen, run Vision OCR, and locate buttons when requested.</string>
</dict>
</plist>
PLIST

plutil -lint "${CONTENTS_DIR}/Info.plist" >/dev/null

# 4. Sign binaries + bundle with a stable local identity so macOS TCC grants survive rebuilds!
KEYCHAIN="${HOME}/Library/Keychains/rivo-signing.keychain-db"
SIGN_ID=""
if [[ -x "${PROJECT_DIR}/scripts/macos/local_signing_identity.sh" ]] || [[ -f "${PROJECT_DIR}/scripts/macos/local_signing_identity.sh" ]]; then
    SIGN_ID="$(bash "${PROJECT_DIR}/scripts/macos/local_signing_identity.sh" 2>/dev/null || true)"
fi

if [[ -n "${SIGN_ID}" ]]; then
    echo "Signing ${APP_NAME} with stable local identity (${SIGN_ID:0:12}...)..."
    for bin in "${SPEECH_BIN}" "${COMPUTER_BIN}"; do
        if [[ -f "${bin}" ]]; then
            codesign --force --sign "${SIGN_ID}" --keychain "${KEYCHAIN}" \
                --entitlements "${ENTITLEMENTS}" --options runtime --timestamp=none "${bin}"
        fi
    done
    codesign --force --sign "${SIGN_ID}" --keychain "${KEYCHAIN}" \
        --entitlements "${ENTITLEMENTS}" --options runtime --timestamp=none \
        --identifier "com.khalid.rivo" "${APP_BUNDLE}"
    echo "Signed with stable local identity (macOS TCC permissions persist across rebuilds)."
else
    echo "Warning: falling back to ad-hoc signing (macOS TCC may reset on rebuild)."
    codesign --force --deep --sign - --identifier "com.khalid.rivo" "${APP_BUNDLE}" >/dev/null 2>&1 || true
fi

echo "Installed and signed: ${APP_BUNDLE}"
