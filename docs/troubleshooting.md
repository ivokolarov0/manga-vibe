# Troubleshooting

[← Back to the README](../README.md)

Docker and every install first; the Windows app has [its own section](#the-windows-app) below.

- **Logs:** `docker logs mangavibe`, or the container's log view in your Docker GUI.
- **"Cannot write to the data folder":** the user the app runs as can't write to the folder mounted
  as `/data`. Give it read and write access (e.g. `chown -R 1000:1000 /path/to/mangavibe-data`, or
  the folder's permission settings on a NAS), then restart the container.
- **Which user it runs as:** the container starts as root and switches to `PUID`:`PGID` if that user
  can read your manga folder; otherwise it stays root and logs why. To use your own user, set
  `PUID`/`PGID` to its ids (`id -u`, `id -g`).
- **"Delete series" is greyed out:** the dialog says why. *Mounted read-only*: remove `:ro` from the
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
  The log says `Watching /manga for changes` or `checking it every 30 seconds`. If nothing shows up,
  set `WATCH_FOLDERS=poll`, or tap **Rescan all** in **Settings**. Either way a full scan runs every
  6 hours (`RESCAN_HOURS`).
- **"Refused: this request came from another website":** MangaVibe only takes changes (saving,
  deleting, installing) from its own page, so another website open in your browser can't make them.
  Scripts and tools that call the API directly (no browser) aren't affected. Behind a reverse proxy
  that changes the address, let it pass the original one on (`X-Forwarded-Host`).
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
