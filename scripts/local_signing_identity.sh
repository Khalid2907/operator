#!/usr/bin/env bash
# Ensure a stable local self-signed Code Signing identity so macOS TCC permissions
# (Accessibility, Screen Recording, Microphone, Speech Recognition) survive Rivo.app rebuilds!
#
# Adapted from Freefall's local-identity pattern (MIT).
# Prints the 40-char SHA-1 identity hash to stdout on success, or exits non-zero if unavailable.
set -euo pipefail

KEYCHAIN="${HOME}/Library/Keychains/rivo-signing.keychain-db"
VAULT_DIR="${RIVO_PRIVATE_DIR:-${HOME}/.rivo-private}"
PASS_FILE="${VAULT_DIR}/signing-keychain.pass"
CERT_CN="Rivo Local Signing"

mkdir -p "${VAULT_DIR}"
chmod 700 "${VAULT_DIR}"

# Reuse existing identity if already present in the dedicated keychain.
# Note: use `find-certificate -Z` (NOT `find-identity -v`) because self-signed local
# certs are not rooted in an Apple CA, so `-v` reports 0 valid identities and would
# otherwise generate a fresh duplicate certificate on every rebuild.
find_identity() {
    if [[ ! -f "${KEYCHAIN}" ]]; then
        return 0
    fi
    security find-certificate -c "${CERT_CN}" -Z "${KEYCHAIN}" 2>/dev/null \
        | awk '/SHA-1/{ print $3; exit }'
}

if [[ -f "${KEYCHAIN}" && -f "${PASS_FILE}" ]]; then
    PASS="$(cat "${PASS_FILE}")"
    security unlock-keychain -p "${PASS}" "${KEYCHAIN}" >/dev/null 2>&1 || true
    EXISTING="$(find_identity)"
    if [[ -n "${EXISTING}" ]]; then
        echo "${EXISTING}"
        exit 0
    fi
fi

if ! command -v openssl >/dev/null 2>&1; then
    echo "openssl not found; cannot create stable local signing identity" >&2
    exit 1
fi

# Generate strong random password stored 0600 inside isolated ~/.rivo-private vault
if [[ ! -f "${PASS_FILE}" ]]; then
    openssl rand -hex 24 > "${PASS_FILE}"
    chmod 600 "${PASS_FILE}"
fi
PASS="$(cat "${PASS_FILE}")"

# Create dedicated signing keychain if missing
if [[ ! -f "${KEYCHAIN}" ]]; then
    security create-keychain -p "${PASS}" "${KEYCHAIN}" >/dev/null
    security set-keychain-settings -lut 21600 "${KEYCHAIN}" >/dev/null || true
fi
security unlock-keychain -p "${PASS}" "${KEYCHAIN}" >/dev/null

# Add signing keychain to user search list without losing existing keychains
CURRENT_LIST=()
while IFS= read -r line; do
    cleaned="$(echo "${line}" | sed 's/^[[:space:]]*"//; s/"[[:space:]]*$//')"
    [[ -n "${cleaned}" ]] && CURRENT_LIST+=("${cleaned}")
done < <(security list-keychains -d user)

FOUND_IN_LIST=0
for kc in "${CURRENT_LIST[@]}"; do
    if [[ "${kc}" == "${KEYCHAIN}" ]]; then
        FOUND_IN_LIST=1
        break
    fi
done
if [[ "${FOUND_IN_LIST}" -eq 0 ]]; then
    security list-keychains -d user -s "${CURRENT_LIST[@]}" "${KEYCHAIN}" >/dev/null
fi

TMPDIR_CERT="$(mktemp -d)"
trap 'rm -rf "${TMPDIR_CERT}"' EXIT

cat > "${TMPDIR_CERT}/ext.cnf" <<EOF
[req]
distinguished_name = dn
x509_extensions = v3_codesign
prompt = no

[dn]
CN = ${CERT_CN}

[v3_codesign]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, codeSigning
EOF

openssl req -x509 -newkey rsa:2048 -nodes \
    -keyout "${TMPDIR_CERT}/key.pem" \
    -out "${TMPDIR_CERT}/cert.pem" \
    -days 3650 \
    -config "${TMPDIR_CERT}/ext.cnf" >/dev/null 2>&1

openssl pkcs12 -export \
    -inkey "${TMPDIR_CERT}/key.pem" \
    -in "${TMPDIR_CERT}/cert.pem" \
    -out "${TMPDIR_CERT}/identity.p12" \
    -passout "pass:${PASS}" \
    -legacy >/dev/null 2>&1 \
|| openssl pkcs12 -export \
    -inkey "${TMPDIR_CERT}/key.pem" \
    -in "${TMPDIR_CERT}/cert.pem" \
    -out "${TMPDIR_CERT}/identity.p12" \
    -passout "pass:${PASS}" >/dev/null 2>&1

security import "${TMPDIR_CERT}/identity.p12" \
    -k "${KEYCHAIN}" \
    -P "${PASS}" \
    -T /usr/bin/codesign \
    -T /usr/bin/security >/dev/null

security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "${PASS}" "${KEYCHAIN}" >/dev/null 2>&1 || true

# Note: do NOT run `add-trusted-cert` blindly if it pops an admin prompt;
# codesign accepts the local cert directly, and TCC tracks the stable DR (designated requirement).
HASH="$(security find-identity -p codesigning "${KEYCHAIN}" 2>/dev/null \
    | awk -v cn="${CERT_CN}" 'index($0, cn) { print $2; exit }')"

if [[ -z "${HASH}" ]]; then
    echo "Failed to locate newly created code signing identity" >&2
    exit 1
fi

echo "${HASH}"
