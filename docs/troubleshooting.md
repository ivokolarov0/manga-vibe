# Troubleshooting

[← Back to the README](../README.md)

Docker and every install first; the Windows app and the Mac app have their own sections below
([Windows](#the-windows-app), [Mac](#the-mac-app)).

- **Logs:** `docker logs mangavibe`, or the container's log view in your Docker GUI.
- **"Cannot write to the data folder":** the user the app runs as can't write to the folder mounted
  as `/data`. Give it read and write access (e.g. `chown -R 1000:1000 /path/to/mangavibe-data`, or
  the folder's permission settings on a NAS), then restart the container.
- **Which user it runs as:** the container starts as root and switches to `PUID`:`PGID` if that user
  can read your manga folder; otherwise it stays root and logs why. To use your own user, set
  `PUID`/`PGID` to its ids (`id -u`, `id -g`).
- **A series, chapter or volume can't be deleted:** the dialog says why. *Mounted read-only*: remove `:ro` from the
  manga folder (on a Synology, untick **Read-only** in the container's volume settings) and recreate
  the container. *Can't delete files in this folder*: the user the app runs as may not write there;
  give it write access, or set `PUID`/`PGID` to the user that owns the files.
- **"id already in use" when starting the container (Synology):** Docker kept the old container's
  state after a stop or an edit. Restart **Container Manager** (Package Center → Stop, then Run), or
  the NAS. Your library and settings are kept; they live in the `/data` folder.
- **Adding another library folder:** mount it into the container, e.g. as `/manga2`, and
  restart. Then go to **Settings** → **Library folders** → **+ Add folder** and pick it. Its series
  show in a new library named like the folder; its **Library** setting can point it at another one.
  **Remove** takes it out of the app again; your files are not touched.
- **Forgot a library's password:** set `CLEAR_LIBRARY_PASSWORD` to the library's name (or `all`), restart
  once, then remove the variable again. Outside Docker:
  `python -m app.plugins.builtin.libraries.core clear-password <name>`.
- **Don't want separate libraries at all:** switch off **Libraries** in **Settings → Plugins** (remove
  the libraries' passwords first). Everything shows in one list; switch it on again to get them back.
- **A new series or chapter doesn't show up:** MangaVibe notices new files by itself, about 10
  seconds after the copy finishes (30 seconds on a network share or with Docker Desktop on Windows).
  The log says `Watching /manga for changes` or `checking it every 30 seconds or more`. The second is
  also for a library with more folders than Linux can watch (`inotify watch limit reached`); a big one on
  a slow disk is checked less often, up to 10 minutes apart. If nothing shows up, set
  `WATCH_FOLDERS=poll`, or tap **Rescan all** in **Settings**. Either way a full scan runs every
  6 hours (`RESCAN_HOURS`).
- **A book you changed in place still shows the old pages:** in a library that is checked every 30 seconds
  or more (also with `WATCH_FOLDERS=poll`), a file written over under the same name, e.g. by a tagging tool
  or `rsync --inplace`, can go unnoticed until the next full scan. Tap **Rescan** on the series' page.
- **"Refused: this request came from another website":** MangaVibe only takes changes (saving,
  deleting, installing) from its own page, so another website open in your browser can't make them.
  Scripts and tools that call the API directly (no browser) aren't affected. Behind a reverse proxy
  that changes the address, let it pass the original one on (`X-Forwarded-Host`).
- **"MangaVibe doesn't know the address …":** without accounts, MangaVibe only answers to its IP
  address and to names of your home network (`nas`, `nas.local`, `manga.home.arpa`, Tailscale's
  `….ts.net`), so a website can't pretend to be it. If you open it by a name of your own, such as
  `manga.example.com` behind a reverse proxy, either set `ALLOWED_HOSTS=manga.example.com` and
  restart, or open MangaVibe by its IP address and switch on **Accounts** in **Settings → Plugins**.
- **MangaVibe stays empty or is refused inside a dashboard** (Homarr, Home Assistant, Organizr...): only
  a dashboard on the same server, or one with a home network name (`home.local`, `dash.home.arpa`), may
  show MangaVibe in its page. For another address, set `FRAME_SITES` to the dashboard's, e.g.
  `FRAME_SITES=https://home.example.com` or `FRAME_SITES=http://192.168.1.20:*`, and restart.
- **A file is broken or can't be read:** it's listed in **Settings → Needs attention → Errors**, with
  what's inside it. Replace the file; the next scan picks the new one up.
- **A new version doesn't start:** after 3 failed starts in a row, MangaVibe goes back to the previous
  version by itself.
- **Going back to the code in the image:** stop the container, delete `code/current` in the data
  folder, start it again.

## The Windows app

For the [MangaVibe app](install/windows.md#the-mangavibe-app) (the installer). Its data is in
`%LOCALAPPDATA%\MangaVibe`; paste that into File Explorer's address bar to open it.

- **The log:** tray icon → **Open log folder**, or `%LOCALAPPDATA%\MangaVibe\logs\mangavibe.log`. It
  has what the app writes and what the launcher does (`[launcher]` lines: starts, restarts, going back
  to an earlier version). The one before it is `mangavibe.1.log`.
- **"Port 8090 is used by another program":** another program has that port. Quit MangaVibe from the
  tray, open `%LOCALAPPDATA%\MangaVibe\launcher.json` in Notepad, change `"port": 8090` to e.g. `8091`,
  save, start MangaVibe again, and use `http://localhost:8091` (and that port on your phone).
- **Nothing happens when I start it:** it may be in the tray already (the ^ next to the clock): click
  its icon. Starting it again also brings an open window back. If there's no icon either, look at the
  end of the log.
- **"Windows protected your PC" when installing:** the installer isn't signed with a paid certificate
  yet. **More info → Run anyway**. Check the file against the `.sha256` on the releases page if you want
  to be sure it's the published one: `Get-FileHash .\MangaVibe-<version>-setup.exe` in PowerShell.
- **The antivirus blocks or deletes something:** MangaVibe is plain Python (`pythonw.exe`) with 7-Zip,
  and some antivirus programs distrust that. Allow `%LOCALAPPDATA%\Programs\MangaVibe` in your
  antivirus, then install again over the old one (your data is kept). A very slow first start or scan
  can also be the antivirus checking every page it reads.
- **The window stays empty or MangaVibe opens in the browser instead:** the window needs Microsoft's
  **WebView2 Runtime**, which Windows 11 has and Windows 10 gets with Edge. Without it MangaVibe opens
  in your browser and works the same. To get the window, install the "Evergreen Bootstrapper" from
  [Microsoft's WebView2 page](https://developer.microsoft.com/microsoft-edge/webview2/) and start
  MangaVibe again.
- **The phone can't connect:** MangaVibe only listens to the PC itself unless **Let phones and tablets
  on my network connect** was ticked. See [On your phone](install/windows.md#on-your-phone). If it
  was ticked: Windows Security → Firewall & network protection → **Allow an app through firewall**:
  **Python** must be allowed on **Private**, and your Wi-Fi must be set to a private network
  (Settings → Network & internet → your network → **Private network**).
- **"This version needs a new installer":** download the new `setup.exe` from the release and run it
  over the old one; see [When a version needs a new installer](install/windows.md#when-a-version-needs-a-new-installer).
- **Going back to the code that came with the installer:** quit MangaVibe from the tray, delete
  `code\current` in `%LOCALAPPDATA%\MangaVibe`, start it again. (Or **Settings → Updates → Go back to
  an earlier version** while it runs.)
- **A fresh start without losing the library:** uninstall and keep the data (answer **No**), then
  install again.

## The Mac app

For the [MangaVibe app](install/mac.md#the-mangavibe-app) (the `.dmg`). Its data is in
`~/Library/Application Support/MangaVibe`; in Finder, **Go → Go to Folder…** (⇧⌘G) and paste that.

- **The log:** menu bar icon → **Open log folder**, or `~/Library/Logs/MangaVibe/mangavibe.log` (Console.app
  lists it under **Log Reports**). It has what the app writes and what the launcher does (`[launcher]`
  lines: starts, restarts, going back to an earlier version). The one before it is `mangavibe.1.log`.
- **"Apple could not verify 'MangaVibe' is free of malware"** (older macOS: "can't be opened because
  Apple cannot check it for malicious software"): the app isn't notarized by Apple, and won't be (that
  costs $99 a year; see [the note](install/mac.md#the-mangavibe-app)). **Done** (or
  **OK**), then **Open Anyway** in Privacy & Security; see
  [Install, step 3](install/mac.md#2-install). Check the `.dmg` against the `.sha256` on the releases page
  if you want to be sure it's the published one: `shasum -a 256 ~/Downloads/MangaVibe-*.dmg`.
- **"MangaVibe is damaged and can't be opened":** macOS says this about some downloaded apps it can't
  check, though nothing is broken. Make sure the `.dmg` matches its `.sha256`, then in Terminal:
  `xattr -dr com.apple.quarantine /Applications/MangaVibe.app` and open it again.
- **"Port 8090 is used by another program":** another program has that port. On the first start,
  choose another port there. Later: quit MangaVibe, change `"port": 8090` to e.g. `8091` in
  `~/Library/Application Support/MangaVibe/launcher.json`, open it again, and use
  `http://localhost:8091` (and that port on your phone).
- **It opens another MangaVibe in the browser** (e.g. the one in Docker, with a different library):
  that one already answers on the app's port, so the app takes it for itself and opens it. Stop the
  Docker container, or give the app another port as above.
- **Nothing happens when I open it:** it may be running already with its window closed: click
  MangaVibe in the Dock, or the book icon in the menu bar. If there's neither, look at the end of the log.
- **No book icon in the menu bar:** a full menu bar hides icons that don't fit (on a MacBook, behind the
  camera notch): quit an app with a menu bar icon, or hold ⌘ and drag icons to make room. On macOS 26,
  **System Settings → Menu Bar** must allow MangaVibe. The Dock icon still opens the window.
- **The phone can't connect:** MangaVibe only listens to the Mac itself unless **Let phones and tablets
  on my network connect** was ticked. See [On your phone](install/mac.md#on-your-phone). If it was
  ticked and the firewall is on: **System Settings → Network → Firewall → Options** (macOS 11–12:
  **System Preferences → Security & Privacy → Firewall → Firewall Options**) must allow incoming
  connections for MangaVibe (it may be listed as **python3.12**).
- **"This version needs a new download of the app":** download the new `.dmg` from the release and drag
  MangaVibe onto Applications again; see
  [When a version needs a new download of the app](install/mac.md#when-a-version-needs-a-new-download-of-the-app).
- **Going back to the code that came with the app:** quit MangaVibe, delete `code/current` in its data
  folder, open it again. (Or **Settings → Updates → Go back to an earlier version** while it runs.)
- **Changing what the first start asked:** the folders are in **Settings → Library folders**; the port
  and **phones and tablets** (`"host"`) in `launcher.json` in the data folder (quit MangaVibe first).
  The first-run page itself shows only on the very first start: no `launcher.json` and no database
  (`mangavibe.db`) in the data folder yet.

## The Linux app

For the [MangaVibe app](install/linux.md#the-mangavibe-app) (the AppImage or the tarball). Its data
is in `~/.local/share/mangavibe`.

- **The log:** tray icon → **Open log folder**, or `~/.local/share/mangavibe/logs/mangavibe.log`. It
  has what the app writes and what the launcher does (`[launcher]` lines: starts, restarts, going back
  to an earlier version, why there is no window or tray icon). The one before it is
  `mangavibe.1.log`. Started from a terminal, MangaVibe shows the same lines there.
- **Double-clicking the AppImage does nothing:** it isn't allowed to run yet: `chmod +x` it (see
  [Install](install/linux.md#2-install)). From a terminal you see why it doesn't start.
- **"Cannot mount AppImage" or "fusermount3: not found":** the AppImage mounts itself with FUSE.
  Install it (`sudo apt install fuse3`, `sudo dnf install fuse3`), or start it as
  `./MangaVibe-*.AppImage --appimage-extract-and-run` (slower to start), or use the tarball. Unlike
  older AppImages it doesn't need `libfuse2`.
- **"MangaVibe can't run its Python here":** the system is 32-bit (32-bit Raspberry Pi OS, even on a
  Pi 4 or 5) or musl-based (Alpine). Use Docker, or the 64-bit Raspberry Pi OS.
- **It opens in the browser, not in its own window:** WebKitGTK isn't installed, or the system is
  older than the window supports (Ubuntu 22.04, Debian 12, Fedora 36). The log's first lines say which.
  See [The window and the tray icon](install/linux.md#the-window-and-the-tray-icon) for the package.
- **No tray icon, and closing the window quits MangaVibe:** the desktop shows no tray icons (GNOME
  without the AppIndicator extension), or the AppIndicator library is missing. See
  [The window and the tray icon](install/linux.md#the-window-and-the-tray-icon).
- **"Port 8090 is used by another program":** another program has that port. On the first start,
  choose another port there. Later: quit MangaVibe, change `"port": 8090` to e.g. `8091` in
  `~/.local/share/mangavibe/launcher.json` (no such file, because it started without a window? create
  it with `{"port": 8091}` in it), start it again, and use `http://localhost:8091` (and that port on
  your phone).
- **It opens another MangaVibe in the browser** (e.g. the one in Docker, with a different library):
  that one already answers on the app's port, so the app takes it for itself and opens it. Stop the
  Docker container, or give the app another port as above.
- **The phone can't connect:** MangaVibe only listens to this computer unless **Let phones and tablets
  on my network connect** was ticked (or `"host": "0.0.0.0"` is in `launcher.json`), and a firewall
  may block the port. See [On your phone](install/linux.md#on-your-phone).
- **The menu entry or Start at login runs an old AppImage:** start the AppImage you keep once from
  its new place; MangaVibe moves both entries to it.
- **`install.sh` says MangaVibe doesn't stop:** it asks the running MangaVibe to quit, and when that
  can't be asked (no window or tray, a service, or `install.sh` runs over SSH) stops it as logging out
  would. One that still runs after 30 seconds is stuck: quit it from its tray icon, or
  `systemctl --user stop mangavibe` for a service, or end it (`pkill -f MangaVibe/launcher.py`), then
  run `install.sh` again.
- **"This version needs a new download of the app":** see
  [When a version needs a new download of the app](install/linux.md#when-a-version-needs-a-new-download-of-the-app).
- **Going back to the code that came with the app:** quit MangaVibe, delete `code/current` in its data
  folder, start it again. (Or **Settings → Updates → Go back to an earlier version** while it runs.)
- **Changing what the first start asked:** the folders are in **Settings → Library folders**; the port
  and **phones and tablets** (`"host"`) in `launcher.json` in the data folder (quit MangaVibe first).
  The first-run page itself shows only on the very first start with a window: no `launcher.json` and
  no database (`mangavibe.db`) in the data folder yet.
