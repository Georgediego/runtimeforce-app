#!/usr/bin/env bash
# Build-time only: compiles Tailwind and copies vendored libraries and fonts.
# The outputs are committed, so running RuntimeForce never needs Node or a CDN.
# Usage: scripts/build_assets.sh [--server /path/to/runtimeforce-server]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="${RF_ASSET_BUILD_DIR:-$HOME/.cache/runtimeforce-assets}"
SERVER=""
if [[ "${1:-}" == "--server" ]]; then SERVER="${2:?server path required}"; fi

mkdir -p "$BUILD"
if [[ ! -d "$BUILD/node_modules/tailwindcss" ]]; then
  (cd "$BUILD" && npm init -y >/dev/null && npm install --silent \
    tailwindcss@3.4.19 @fontsource/ibm-plex-sans@5 @fontsource/ibm-plex-mono@5 \
    lucide@0.577.0 marked@15 prismjs@1.29.0 xterm@5.3.0 xterm-addon-fit@0.8.0 monaco-editor@0.45.0 \
    @fortawesome/fontawesome-free@6.5.1 @lobehub/icons-static-svg@1.107.0)
fi
NM="$BUILD/node_modules"

copy_fonts() {
  local dest="$1/static/fonts"
  mkdir -p "$dest"
  for w in 400 500 600; do for s in latin cyrillic; do
    cp "$NM/@fontsource/ibm-plex-sans/files/ibm-plex-sans-$s-$w-normal.woff2" "$dest/ibm-plex-sans-$s-$w.woff2"
  done; done
  for w in 400 500; do for s in latin cyrillic; do
    cp "$NM/@fontsource/ibm-plex-mono/files/ibm-plex-mono-$s-$w-normal.woff2" "$dest/ibm-plex-mono-$s-$w.woff2"
  done; done
  cp "$NM/@fontsource/ibm-plex-sans/LICENSE" "$dest/OFL-IBM-Plex.txt"
}

# Local app.
APP="$ROOT/app"
copy_fonts "$APP"
cp "$ROOT/design/tokens.css" "$APP/static/css/tokens.css"
V="$APP/static/vendor"
rm -rf "$V"; mkdir -p "$V/prism/components" "$V/xterm" "$V/monaco"
cp "$NM/lucide/dist/umd/lucide.min.js" "$V/lucide.min.js"
cp "$NM/marked/marked.min.js" "$V/marked.min.js"
cp "$NM/prismjs/prism.js" "$V/prism/prism.js"
cp "$NM/prismjs/themes/prism-tomorrow.min.css" "$V/prism/prism-tomorrow.min.css"
for lang in python javascript typescript bash json; do
  cp "$NM/prismjs/components/prism-$lang.min.js" "$V/prism/components/"
done
cp "$NM/xterm/css/xterm.css" "$NM/xterm/lib/xterm.js" "$V/xterm/"
cp "$NM/xterm-addon-fit/lib/xterm-addon-fit.js" "$V/xterm/"
cp -r "$NM/monaco-editor/min/vs" "$V/monaco/vs"
find "$V/monaco" -name "*.map" -delete
(cd "$ROOT" && "$NM/.bin/tailwindcss" -c design/tailwind.config.js -i design/tailwind.input.css \
  -o app/static/css/tailwind.css --minify)

# Server site (optional).
if [[ -n "$SERVER" ]]; then
  copy_fonts "$SERVER/app"
  cp "$ROOT/design/tokens.css" "$SERVER/app/static/css/tokens.css"
  SV="$SERVER/app/static/vendor"
  rm -rf "$SV"; mkdir -p "$SV/fontawesome/css" "$SV/provider-icons"
  cp "$NM/@fortawesome/fontawesome-free/css/all.min.css" "$SV/fontawesome/css/"
  cp -r "$NM/@fortawesome/fontawesome-free/webfonts" "$SV/fontawesome/"
  cp "$NM/@fortawesome/fontawesome-free/LICENSE.txt" "$SV/fontawesome/"
  for icon in anthropic cerebras deepseek gemini grok groq lmstudio microsoft ollama openai openrouter sambanova; do
    cp "$NM/@lobehub/icons-static-svg/icons/$icon.svg" "$SV/provider-icons/"
  done
  (cd "$SERVER" && "$NM/.bin/tailwindcss" -c design/tailwind.config.js -i design/tailwind.input.css \
    -o app/static/css/tailwind.css --minify)
fi
echo "Assets built."
