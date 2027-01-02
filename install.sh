#!/bin/sh
# Installs or updates Neo on macOS and Linux, for this user only. No administrator needed.
#   curl -LsSf https://github.com/chwla/neo/releases/latest/download/install.sh | sh
# Program: <root>/app-*, replaced by an update. Your data: <root>/data, never touched here.
# <root> is ~/Library/Application Support/Neo on macOS, ~/.local/share/neo on Linux.
set -eu

FROM="${NEO_INSTALL_FROM:-https://github.com/chwla/neo/releases/latest/download}"
PYTHON="${NEO_INSTALL_PYTHON:-3.13}"
UV_VERSION=0.11.26

say() { printf '%s\n' "$*"; }
fail() { printf 'Neo was not installed: %s\n' "$*" >&2; exit 1; }
sha256() { if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }
fetch() {
  case "$1" in
    http*) curl --proto '=https' --tlsv1.2 -fL --retry 3 --connect-timeout 30 --speed-time 60 --progress-bar -o "$2" "$1" || fail "could not download $1" ;;
    *) cp "$1" "$2" || fail "could not read $1" ;;
  esac
}

# A small app: Neo's icon in the menu bar. Made on this computer, so it needs no signing.
mac_app() {
  rm -rf "$1"; mkdir -p "$1/Contents/MacOS" "$1/Contents/Resources"
  ln -sf "$ROOT/neo" "$1/Contents/Resources/neo"
  sips -s format icns "$KEEP/frontend/dist/icon-512.png" --out "$1/Contents/Resources/Neo.icns" >/dev/null 2>&1 || true
  cat > "$1/Contents/MacOS/Neo" <<'END'
#!/bin/sh
exec "$(dirname "$0")/../Resources/neo" app
END
  chmod 755 "$1/Contents/MacOS/Neo"
  cat > "$1/Contents/Info.plist" <<'END'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>Neo</string>
<key>CFBundleIdentifier</key><string>local.neo.launcher</string>
<key>CFBundleExecutable</key><string>Neo</string>
<key>CFBundleIconFile</key><string>Neo</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>1.0</string>
<key>LSUIElement</key><true/>
</dict></plist>
END
}

main() {
  case "$(uname -s)" in
    Darwin) SYSTEM=mac; ROOT="$HOME/Library/Application Support/Neo" ;;
    Linux) SYSTEM=linux; ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/neo" ;;
    *) fail "this script is for macOS and Linux; on Windows use install.ps1" ;;
  esac
  ROOT="${NEO_INSTALL_ROOT:-$ROOT}"
  case "$SYSTEM-$(uname -m)" in
    mac-arm64) UV=aarch64-apple-darwin; SUM=8f7fbf1708399b921857bce71e1d60f0d3ccf52a30caebc1c1a2f175dce13ab6 ;;
    mac-x86_64) UV=x86_64-apple-darwin; SUM=922b460202707dd5f4ccacbadbe7f6a546cc46e82a99bf50ca99a7977a78eddd ;;
    linux-x86_64) UV=x86_64-unknown-linux-gnu; SUM=6426a73c3837e6e2483ee344cbc00f36394d179afcba6183cb77437e67db4af0 ;;
    linux-aarch64) UV=aarch64-unknown-linux-gnu; SUM=befa1a59c91e96eb601b0fd9a97c03dd666f17baba644b2b4db9c59a767e387e ;;
    *) fail "there is no build for $(uname -s) on $(uname -m)" ;;
  esac
  mkdir -p "$ROOT/tools" "$ROOT/data"; chmod 700 "$ROOT" "$ROOT/data"
  TMP="$(mktemp -d "$ROOT/tools/new.XXXXXX")"; APP=
  trap 'rm -rf "$TMP"; [ -z "$APP" ] || rm -rf "$APP"' EXIT
  trap 'exit 130' INT TERM

  if [ "$("$ROOT/tools/uv" --version 2>/dev/null | cut -d' ' -f2)" != "$UV_VERSION" ]; then
    say "Fetching the package installer (uv $UV_VERSION)..."
    fetch "${NEO_INSTALL_UV:-https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$UV.tar.gz}" "$TMP/uv.tar.gz"
    [ -n "${NEO_INSTALL_UV:-}" ] || [ "$(sha256 "$TMP/uv.tar.gz")" = "$SUM" ] || fail "the package installer is damaged; run this again"
    tar -xzf "$TMP/uv.tar.gz" -C "$TMP"; mv "$TMP/uv-$UV/uv" "$ROOT/tools/uv"
  fi

  say "Fetching Neo..."
  fetch "$FROM/neo.tar.gz" "$TMP/neo.tar.gz"; fetch "$FROM/neo.tar.gz.sha256" "$TMP/neo.sha256"
  [ "$(sha256 "$TMP/neo.tar.gz")" = "$(cut -d' ' -f1 "$TMP/neo.sha256")" ] || fail "the download is damaged; run this again"
  APP="$ROOT/app-$(date +%Y%m%d-%H%M%S)-$$"; mkdir "$APP"
  tar -xzf "$TMP/neo.tar.gz" -C "$APP" --strip-components 1

  say "Installing Neo's packages (a few minutes the first time)..."
  (cd "$APP" && UV_PYTHON_INSTALL_DIR="$ROOT/tools/python" "$ROOT/tools/uv" sync --quiet --frozen \
    --no-dev --no-install-project --compile-bytecode --python "$PYTHON") || fail "its packages could not be installed"
  (cd "$APP" && NEO_DATA_DIR="$TMP/check" .venv/bin/python -c 'import app.main' >"$TMP/check.log" 2>&1) \
    || { tail -5 "$TMP/check.log" >&2; fail "it does not start on this computer"; }

  # Written last and moved into place, so an update that fails leaves the old Neo working.
  cat > "$TMP/neo" <<END
#!/bin/sh
# Starts Neo in this terminal. "neo app" starts it with its icon and without a terminal,
# "neo ask" opens the small window of the one that runs. Written by Neo's installer.
export NEO_DATA_DIR="\${NEO_DATA_DIR:-$ROOT/data}"
case "\${1:-}" in app|ask) START=app.desk ;; *) START=app.cli.launch ;; esac
cd "$APP" && exec .venv/bin/python -m "\$START" "\$@"
END
  chmod 755 "$TMP/neo"; mv "$TMP/neo" "$ROOT/neo"
  KEEP="$APP"; APP=
  # A Neo that is still running loads files from its own version, so none is removed then.
  # The version before this one stays in any case.
  if (cd "$KEEP" && .venv/bin/python -m app.core.server_lock "${NEO_DATA_DIR:-$ROOT/data}"); then
    LAST=
    for OLD in "$ROOT"/app-*; do
      [ "$OLD" != "$KEEP" ] || continue
      [ -z "$LAST" ] || rm -rf "$LAST"
      LAST="$OLD"
    done
  else
    say "Neo is still running. Quit it and start it again to use the new version."
  fi

  if [ -z "${NEO_INSTALL_ROOT:-}" ]; then
    mkdir -p "$HOME/.local/bin"; ln -sf "$ROOT/neo" "$HOME/.local/bin/neo"
    if [ "$SYSTEM" = mac ]; then
      mac_app "$HOME/Applications/Neo.app"
      say "Neo is installed. Start it from Spotlight (Command-Space, then Neo) or from the"
      say "Applications folder in your home folder. Its icon is in the menu bar."
    else
      mkdir -p "$HOME/.local/share/applications"
      printf '[Desktop Entry]\nType=Application\nName=Neo\nComment=Your local AI assistant\nExec="%s" app\nIcon=%s\nTerminal=false\nCategories=Utility;\n' \
        "$ROOT/neo" "$KEEP/frontend/dist/icon-192.png" > "$HOME/.local/share/applications/neo.desktop"
      say "Neo is installed. Start it from your applications menu: Neo"
    fi
  fi
  say "Or run:  \"$ROOT/neo\""
  command -v ollama >/dev/null 2>&1 || [ -d /Applications/Ollama.app ] \
    || say "Neo needs Ollama to run models on this computer. Get it from https://ollama.com/download"
}

main
