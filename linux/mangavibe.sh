#!/bin/sh
# Start MangaVibe from its folder (issue #376): the launcher on the folder's own Python. Copied to
# <folder>/mangavibe by linux/make-app.py; the menu entry, the AppImage and a link in ~/.local/bin all
# run this. Arguments go to the launcher: --headless (only the server), --browser, --tray, --help.
# The folder's bytecode is made when it is built, so nothing needs writing into it (an AppImage is
# read-only); downloaded versions keep theirs in the data folder.
here=$(dirname "$(readlink -f "$0")")
unset PYTHONHOME PYTHONPATH PYTHONPYCACHEPREFIX  # a terminal's Python settings must not reach the folder's Python
export PYTHONNOUSERSITE=1
python="$here/python/bin/python3"
if ! "$python" -c "" 2>/dev/null; then  # a shell's "not found" would say nothing useful
    echo "MangaVibe can't run its Python here. It needs a 64-bit system (x86_64 or aarch64; not a" \
         "32-bit Raspberry Pi OS) with glibc 2.17 or newer (not musl, e.g. Alpine). Docker runs" \
         "MangaVibe on more systems." >&2
    exit 1
fi
exec "$python" -s "$here/launcher.py" "$@"
