#!/bin/sh
# Install the G-Codile Inkscape extension for this user (Linux, Inkscape 1.2 and newer).
#   inkscape/install.sh [path to the gcodile program]
# Without an argument it takes .venv/bin/gcodile of this checkout, else gcodile on the PATH.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
prog=${1:-}
if [ -z "$prog" ] && [ -x "$here/../.venv/bin/gcodile" ]; then prog=$(cd "$here/../.venv/bin" && pwd)/gcodile; fi
if [ -z "$prog" ]; then prog=$(command -v gcodile || true); fi
if [ -z "$prog" ] || [ ! -x "$prog" ]; then
    echo "gcodile program not found. Install gcodile first (see README), or pass its path." >&2
    exit 1
fi
dest=${INKSCAPE_EXTENSIONS:-$(inkscape --user-data-directory 2>/dev/null || echo "$HOME/.config/inkscape")/extensions}/gcodile
mkdir -p "$dest"
cp "$here"/gcodile_common.py "$here"/gcodile_window.py "$here"/gcodile_machining.py "$here"/gcodile_set.py "$here"/gcodile_set.inx "$here"/gcodile_make.py "$here"/gcodile_make.inx "$here"/gcodile_progress.py \
   "$here"/gcodile_inlay.py "$here"/gcodile_inlay_common.py "$here"/gcodile_inlay.inx \
   "$here"/gcodile_settings.py "$here"/gcodile_settings_window.py "$here"/gcodile_settings.inx \
   "$here"/gcodile_inlay_help.svg "$dest"/
printf '%s\n' "$prog" > "$dest/gcodile.conf"
echo "Installed into $dest (gcodile program: $prog)."
echo "Restart Inkscape, then find it under Extensions > G-Codile."
