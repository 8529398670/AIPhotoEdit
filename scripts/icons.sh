#!/usr/bin/env bash
# Redraws every app icon from static/icon.svg: the browser-tab favicon.ico,
# the home-screen PNGs, and nothing else. Needs rsvg-convert (librsvg) and
# ImageMagick's magick. Run from anywhere; writes into static/.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
static="$root/static"
svg="$static/icon.svg"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

for tool in rsvg-convert magick; do
  command -v "$tool" >/dev/null || { echo "icons.sh: $tool is not installed" >&2; exit 1; }
done

for size in 16 32 48; do
  rsvg-convert -w "$size" -h "$size" "$svg" -o "$work/icon-$size.png"
done
magick "$work/icon-16.png" "$work/icon-32.png" "$work/icon-48.png" "$static/favicon.ico"

rsvg-convert -w 180 -h 180 "$svg" -o "$static/apple-touch-icon.png"
rsvg-convert -w 192 -h 192 "$svg" -o "$static/icon-192.png"
rsvg-convert -w 512 -h 512 "$svg" -o "$static/icon-512.png"

echo "icons.sh: wrote favicon.ico, apple-touch-icon.png, icon-192.png, icon-512.png in $static"
echo "icons.sh: now bump the ?v= on the icon links in static/index.html, static/docs.html, app/core/error_page.py and static/site.webmanifest, so browsers and the CDN fetch the new files"
