# Install on Windows

[← Back to the README](../../README.md)

> [!CAUTION]
> **Never make MangaVibe reachable from the internet** (no port forwarding, no public reverse proxy).
> It has no login. To read away from home, use a VPN: see [Reading away from home](../away-from-home.md).

There are two ways. **The MangaVibe app** is the easy one: download, run, done. **Docker Desktop** is
for people who already use Docker, or want MangaVibe exactly as it runs on a server or NAS.

- [The MangaVibe app](#the-mangavibe-app) (recommended)
- [Docker Desktop](#docker-desktop)

---

## The MangaVibe app

A normal Windows program: its own window, an icon in the tray, an entry in the Start menu. It needs
Windows 10 or 11 (64-bit) and no admin rights.

### 1. Download

On the **[releases page](https://github.com/ivokolarov0/manga-vibe/releases/latest)**, under
**Assets**, download **`MangaVibe-<version>-setup.exe`** (about 110 MB).

### 2. Install

1. Run the file. Windows may show **"Windows protected your PC"**: click **More info**, then
   **Run anyway**. Windows says this about programs that aren't signed with a paid certificate, which
   MangaVibe isn't (yet). To be sure the file is the one that was published, compare its checksum
   with the `.sha256` file next to it on the releases page: in PowerShell,
   `Get-FileHash .\MangaVibe-<version>-setup.exe`.
2. Click through the setup:
   - **Your manga**: add the folders your manga is in (**Add...**). One folder per series inside, as
     on a NAS. Folders on a NAS work too (`\\nas\manga`). You can skip this and add them later in
     **Settings → Library folders**.
   - **Network**: the port is the number in MangaVibe's address (`http://localhost:8090`); change it
     only if another program uses 8090. Tick **Let phones and tablets on my network connect** to
     read on your phone (see [On your phone](#on-your-phone)).
   - Optional: a desktop shortcut, and **Start MangaVibe when I sign in**.
3. At the end MangaVibe opens. The first scan starts by itself; covers and details fill in over the
   next minutes.

It installs for you only, in `%LOCALAPPDATA%\Programs\MangaVibe`: no administrator prompt.

### Using it

- **The window** is MangaVibe; links to other sites (AniList, MangaBaka) open in your browser.
  Fullscreen in the reader takes the whole screen; **Esc** leaves it.
- **Closing the window keeps MangaVibe running in the tray** (next to the clock), so your phone can
  still read. Click the tray icon to open it again. Its menu has:
  - **Open MangaVibe**, **Open in browser** (`http://localhost:8090` works in any browser too)
  - **Start with Windows**: starts MangaVibe in the tray when you sign in, without a window
  - **Open log folder**: for when something goes wrong
  - **Quit MangaVibe**: stops it completely
- **Starting MangaVibe again** (Start menu, shortcut) while it runs brings its window back.

### On your phone

Phones and tablets reach MangaVibe through your network, so it has to allow that: tick **Let phones
and tablets on my network connect** in the setup. Windows then asks once whether **Python** may use
the network: choose **Private networks** and **Allow**.

Then see [Phone and Android app](../phone.md). You'll need the PC's address: Settings → Network &
internet → Wi-Fi (or Ethernet) → your network → **IPv4 address**, and the port (8090 unless you changed
it), e.g. `http://192.168.1.20:8090`.

Skipped it in the setup? Quit MangaVibe from the tray, open `%LOCALAPPDATA%\MangaVibe\launcher.json`
in Notepad, change `"host": "127.0.0.1"` to `"host": "0.0.0.0"`, save, and start MangaVibe again.

### Updates

MangaVibe updates itself like everywhere else: a message when a new version is out, **Update now**,
and it restarts with it. If a new version doesn't start, it goes back to the one before by itself.

#### When a version needs a new installer

Once in a while a version changes the app's own frame (the Python it runs on, the window) and files
alone aren't enough. The update message then says **"This version needs a new installer"** and links
the download: run the new `setup.exe` over the old one. It closes MangaVibe, keeps your library,
progress, settings and folders, and starts it again.

### Where things are

| What | Where |
|---|---|
| The program | `%LOCALAPPDATA%\Programs\MangaVibe` |
| Your MangaVibe data: database, covers, plugins, downloaded updates | `%LOCALAPPDATA%\MangaVibe` |
| Folders, port, phones (`library_paths`, `port`, `host`) | `%LOCALAPPDATA%\MangaVibe\launcher.json` |
| The log | `%LOCALAPPDATA%\MangaVibe\logs\mangavibe.log` (tray → **Open log folder**) |

Your manga folders are only read. MangaVibe changes them only when you ask: **Delete** (a series, a
chapter or a volume), and the **Optimize** and **Zip folders** plugins (off until you switch them on).

### Uninstall

Settings → Apps → Installed apps → **MangaVibe** → **Uninstall**. It stops MangaVibe and removes the
program, the shortcuts and **Start with Windows**, then asks **"Also delete your MangaVibe data?"**:
**No** (the default) keeps your library database, progress and settings, so installing again picks up
where you left off. Your manga files are never touched.

### Moving from Docker to the app

In the Docker version: **Settings → Backup → Export**. In the app: add the same manga folders, then
**Settings → Backup → Import** that file. Progress, lists, edits and settings come along.

---

## Docker Desktop

MangaVibe runs in **Docker Desktop**, a free app that runs programs in their own sealed box. You set
it up once; after that MangaVibe updates itself.

### 1. Install Docker Desktop

1. Download **[Docker Desktop](https://www.docker.com/products/docker-desktop/)** and install it.
   Restart the PC if it asks.
2. Open Docker Desktop and wait until it says **Engine running**. You can skip signing in.

### 2. Start MangaVibe

1. Open **PowerShell**: Start menu → type *PowerShell* → Enter.
2. Paste this line, but first change `D:\Manga` to the folder your manga is in, then press Enter:

   ```powershell
   docker run -d --name mangavibe --restart unless-stopped -p 8090:8090 -v "D:\Manga:/manga" -v "C:\MangaVibe:/data" ivokolarov/mangavibe:latest
   ```

   - To get a folder's path, open it in File Explorer and click the address bar.
   - `C:\MangaVibe` is where MangaVibe keeps its own data (database, covers, plugins). It's created
     for you.
   - `/manga` is mounted read-write so **Delete** can remove series and chapters you don't want. Add `:ro` after `/manga` (`...:/manga:ro`) if MangaVibe should never be able to change your files; deleting is then turned off.

### 3. Open it

Open **http://localhost:8090** in your browser. The first scan starts by itself; covers and details
fill in over the next minutes.

**Start it with the PC:** Docker Desktop → **Settings** → **General** → turn on **Start Docker
Desktop when you sign in**. MangaVibe itself restarts with Docker.

**On your phone:** see [Phone and Android app](../phone.md). You'll need the PC's address:
Settings → Network & internet → Wi-Fi (or Ethernet) → your network → **IPv4 address**.

### When a version needs a new image

MangaVibe updates itself when you tap **Update now**. Once in a while a version needs a new Docker
image, and the update message says so. Your library, progress and settings are kept. In PowerShell:

```powershell
docker pull ivokolarov/mangavibe:latest
docker rm -f mangavibe
```

Then run the same `docker run` line from step 2 again.

## Problems?

See [Troubleshooting](../troubleshooting.md#the-windows-app) (the app) or
[Troubleshooting](../troubleshooting.md) (Docker).
