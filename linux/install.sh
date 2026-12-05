#!/bin/sh
# Install MangaVibe from this folder for you (issue #376), no sudo needed:
#
#   ./install.sh               copy this folder to ~/.local/opt/MangaVibe, add MangaVibe to the
#                              applications menu and ~/.local/bin/mangavibe
#   ./install.sh --uninstall   remove all that again (your library, database and settings stay in
#                              ~/.local/share/mangavibe)
#
# Run it again with a newer folder to update: a running MangaVibe is asked to quit first. The folder
# of an earlier install is replaced; nothing else in ~/.local/opt is touched.
set -eu
here=$(dirname "$(readlink -f "$0")")
opt="${MANGAVIBE_OPT:-$HOME/.local/opt}"
dest="$opt/MangaVibe"
bin="$HOME/.local/bin"

# the folder's own Python, without a terminal's Python settings (as the start script runs it)
py() {  # py <folder> <arguments...>
    folder=$1
    shift
    env -u PYTHONHOME -u PYTHONPATH -u PYTHONPYCACHEPREFIX PYTHONNOUSERSITE=1 "$folder/python/bin/python3" -s -B "$@"
}

# Python's word on the menu entry, the icon and the autostart entry (desktop/linux.py), so the
# installed MangaVibe and this script write the same thing
desktop() {  # desktop <folder> <python code using linux and folder>
    py "$1" -c "import sys; folder = sys.argv[1]; sys.path.insert(0, folder); import linux; $2" "$1"
}

is_mangavibe() {  # an earlier install: never remove a folder that isn't one
    [ -f "$1/base/sha" ] && [ -f "$1/launcher.py" ] && [ -x "$1/mangavibe" ]
}

quit_running() {  # stops here when a running MangaVibe can't be asked to quit (its folder must stay)
    if is_mangavibe "$dest" && ! "$dest/mangavibe" --quit >/dev/null 2>&1; then
        echo "MangaVibe is running and couldn't be asked to quit. Quit it first (the tray icon's menu," >&2
        echo "or: systemctl --user stop mangavibe), then run this again." >&2
        exit 1
    fi
}

if [ "${1:-}" = "--uninstall" ]; then
    quit_running
    if is_mangavibe "$dest"; then
        desktop "$dest" "linux.remove_from_menu(folder)" || true
    fi
    if [ "$(readlink -f "$bin/mangavibe" 2>/dev/null || true)" = "$(readlink -f "$dest/mangavibe" 2>/dev/null || echo none)" ]; then
        rm -f "$bin/mangavibe"
    fi
    if [ -e "$dest" ]; then
        if is_mangavibe "$dest"; then
            rm -rf "$dest"
        else
            echo "$dest isn't a MangaVibe folder, so it was left alone." >&2
            exit 1
        fi
    fi
    echo "MangaVibe was removed. Your library, database and settings are still in ${XDG_DATA_HOME:-$HOME/.local/share}/mangavibe; delete that folder too to remove everything."
    exit 0
fi

if ! is_mangavibe "$here"; then
    echo "Run install.sh from the MangaVibe folder it came in." >&2
    exit 1
fi
if ! py "$here" -c "" 2>/dev/null; then
    "$here/mangavibe" --help >/dev/null  # says why (32-bit, musl) and stops
    exit 1
fi
if [ "$here" != "$(readlink -f "$dest" 2>/dev/null || echo "$dest")" ]; then
    if [ -e "$dest" ] && ! is_mangavibe "$dest"; then
        echo "$dest is there and isn't a MangaVibe folder. Move it away first." >&2
        exit 1
    fi
    quit_running
    mkdir -p "$opt"
    rm -rf "$dest.new"
    cp -a "$here" "$dest.new"  # first next to it, so a full disk doesn't leave half an install
    rm -rf "$dest"
    mv "$dest.new" "$dest"
fi
desktop "$dest" "linux.add_to_menu(folder)"
mkdir -p "$bin"
ln -sf "$dest/mangavibe" "$bin/mangavibe"
echo "MangaVibe is installed in $dest."
echo "Start it from the applications menu, or with: $bin/mangavibe"
case ":$PATH:" in *":$bin:"*) ;; *) echo "(Add $bin to your PATH to start it as just: mangavibe)" ;; esac
