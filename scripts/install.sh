#!/bin/bash
# Install strata-takeout (and strata-filecat if it is checked out next to it) into a private venv and link the tools into ~/.local/bin.
#   scripts/install.sh            venv: ~/.local/share/strata/venv   links: ~/.local/bin/{filecat,strata-takeout-safe-extract,strata-takeout-merge,strata-takeout-inbox,takeout-pull,takeout-extract,setup-exports-disk}
# The extras (strata-python[db] from GitHub main) are for the database loaders (strata-takeout-youtube, -whatsapp, ...).
# Both packages go into ONE venv: filecat finds the `takeout` profile through its entry point group (filecat.profiles).
# Links are replaced atomically, so a running script keeps its old file. Units are in systemd/ (copy or `chezmoi add` them yourself).
set -euo pipefail
HERE=$(cd "$(dirname "$0")/.." && pwd); FC=${STRATA_FILECAT:-$HERE/../strata-filecat}
VENV=${STRATA_VENV:-$HOME/.local/share/strata/venv}; BIN=${BIN:-$HOME/.local/bin}
[ -d "$VENV" ] || uv venv -q "$VENV"
args=(-e "$HERE[youtube,whatsapp,ios,facebook,instagram,googlechat,unified,sms,claude,xai,reddit,posts,openai]"); [ -d "$FC" ] && args+=(-e "$FC") || echo "note: $FC not found: filecat is not installed (strata-filecat is optional)" >&2
# filecat's database layer, omarchy-db, is in the public repo jburnhams/database (not on PyPI): from GitHub main, not
# from a local clone whose branch other work may switch. Needed before filecat's code that imports it.
[ -d "$FC" ] && args=("omarchy-db @ git+https://github.com/jburnhams/database@main#subdirectory=python" "${args[@]}")
uv pip install -q --python "$VENV/bin/python" "${args[@]}"
mkdir -p "$BIN"
link() { ln -s "$1" "$BIN/.$2.new" && mv -T "$BIN/.$2.new" "$BIN/$2"; echo "$BIN/$2 -> $1"; }
link "$VENV/bin/strata-takeout-safe-extract" strata-takeout-safe-extract
link "$VENV/bin/strata-takeout-merge" strata-takeout-merge   # takeout-extract merges every archive through it, so it must be on the PATH
link "$VENV/bin/strata-takeout-inbox" strata-takeout-inbox
link "$VENV/bin/strata-takeout-youtube" strata-takeout-youtube
link "$VENV/bin/strata-takeout-whatsapp" strata-takeout-whatsapp
link "$VENV/bin/strata-takeout-facebook" strata-takeout-facebook
link "$VENV/bin/strata-takeout-instagram" strata-takeout-instagram
link "$VENV/bin/strata-takeout-googlechat" strata-takeout-googlechat
link "$VENV/bin/strata-takeout-reddit" strata-takeout-reddit
link "$VENV/bin/strata-takeout-iphone" strata-takeout-iphone
link "$VENV/bin/strata-takeout-unified" strata-takeout-unified
link "$VENV/bin/strata-takeout-pim" strata-takeout-pim
link "$VENV/bin/strata-takeout-sms" strata-takeout-sms
link "$VENV/bin/strata-takeout-claude" strata-takeout-claude
link "$VENV/bin/strata-takeout-xai" strata-takeout-xai
link "$VENV/bin/strata-takeout-openai" strata-takeout-openai
# gmail needs its own extra (strata-models-client); linked only where it was installed
[ -x "$VENV/bin/strata-takeout-gmail" ] && link "$VENV/bin/strata-takeout-gmail" strata-takeout-gmail
[ -x "$VENV/bin/filecat" ] && link "$VENV/bin/filecat" filecat
for s in scripts/google/takeout-pull scripts/google/takeout-extract scripts/setup-exports-disk; do link "$HERE/$s" "$(basename "$s")"; done
