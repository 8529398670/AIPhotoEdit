#!/usr/bin/env bash
# Download the InsightFace buffalo_l face models the People feature needs.
# See app/core/faces.py for what they do. The weights are licensed for
# non-commercial use only.
#
# Usage: misc/face_models.sh [target_dir]
#
# target_dir defaults to ~/.config/aiphotoedit/models, where scripts/run.sh
# looks. The Docker build passes /app/face-models. Nothing is downloaded when
# both files are already there with the right hashes.
set -euo pipefail

URL="https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
ZIP_SHA256="80ffe37d8a5940d59a7384c201a2a38d4741f2f3c51eef46ebb28218a7b0ca2f"
DETECTOR="det_10g.onnx"
DETECTOR_SHA256="5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91"
RECOGNIZER="w600k_r50.onnx"
RECOGNIZER_SHA256="4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43"

TARGET="${1:-${HOME}/.config/aiphotoedit/models}"

# Hashing goes through python3 because sha256sum (Linux) and shasum (macOS)
# are not both present everywhere; python3 is needed for the app anyway.
sha256() {
  python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$1"
}

verify() {
  local file="$1" expected="$2"
  if [ "$( sha256 "$file" )" != "$expected" ]; then
    echo "Checksum mismatch for $file" >&2
    return 1
  fi
}

installed() {
  [ -f "${TARGET}/${DETECTOR}" ] && [ -f "${TARGET}/${RECOGNIZER}" ] \
    && verify "${TARGET}/${DETECTOR}" "$DETECTOR_SHA256" 2>/dev/null \
    && verify "${TARGET}/${RECOGNIZER}" "$RECOGNIZER_SHA256" 2>/dev/null
}

if installed; then
  echo "Face models already in ${TARGET}"
  exit 0
fi

WORK="$( mktemp -d )"
trap 'rm -rf "$WORK"' EXIT

echo "Downloading $URL"
curl -fsSL --proto '=https' --tlsv1.2 -o "${WORK}/buffalo_l.zip" "$URL"
verify "${WORK}/buffalo_l.zip" "$ZIP_SHA256"

# Only two of the five models in the pack are used, so only those are
# extracted. Names are taken from a fixed list, never from the archive.
python3 - "${WORK}/buffalo_l.zip" "$WORK" "$DETECTOR" "$RECOGNIZER" <<'PY'
import sys
import zipfile

archive, folder, *names = sys.argv[1:]
with zipfile.ZipFile(archive) as pack:
    for name in names:
        with pack.open(name) as source, open(f"{folder}/{name}", "wb") as out:
            out.write(source.read())
PY
verify "${WORK}/${DETECTOR}" "$DETECTOR_SHA256"
verify "${WORK}/${RECOGNIZER}" "$RECOGNIZER_SHA256"

mkdir -p "$TARGET"
cp "${WORK}/${DETECTOR}" "${WORK}/${RECOGNIZER}" "$TARGET/"
chmod 644 "${TARGET}/${DETECTOR}" "${TARGET}/${RECOGNIZER}"
echo "Installed ${DETECTOR} and ${RECOGNIZER} into ${TARGET}"
