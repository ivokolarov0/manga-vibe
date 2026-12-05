#!/bin/sh
# Start MangaVibe from its folder (issue #376): the launcher on the folder's own Python. Copied to
# <folder>/mangavibe by linux/make-app.py; the menu entry, the AppImage and a link in ~/.local/bin all
# run this. Arguments go to the launcher: --headless (only the server), --browser, --tray, --help.
# Nothing is written into the folder (an AppImage is read-only): bytecode goes to ~/.cache/mangavibe.
here=$(dirname "$(readlink -f "$0")")
unset PYTHONHOME PYTHONPATH  # a terminal's Python settings must not reach the folder's Python
export PYTHONNOUSERSITE=1
cache=${XDG_CACHE_HOME:-}
case "$cache" in /*) ;; *) cache="$HOME/.cache" ;; esac  # a relative one is invalid (XDG spec)
export PYTHONPYCACHEPREFIX="$cache/mangavibe/pycache"
python="$here/python/bin/python3"
if ! "$python" -c "" 2>/dev/null; then  # e.g. Alpine: a shell's "not found" would say nothing useful
    echo "MangaVibe can't run its Python here: it needs glibc 2.17 or newer on an x86_64 or aarch64" \
         "processor (not musl, e.g. Alpine). Docker runs MangaVibe on those." >&2
    exit 1
fi
exec "$python" -s "$here/launcher.py" "$@"
