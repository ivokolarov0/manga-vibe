# Install on a Mac

[← Back to the README](../../README.md)

> [!CAUTION]
> **Never make MangaVibe reachable from the internet** (no port forwarding, no public reverse proxy).
> It has no login. To read away from home, use a VPN: see [Reading away from home](../away-from-home.md).

There are two ways. **The MangaVibe app** is the easy one: download, drag to Applications, done.
**Docker Desktop** is for people who already use Docker, or want MangaVibe exactly as it runs on a
server or NAS.

- [The MangaVibe app](#the-mangavibe-app) (recommended)
- [Docker Desktop](#docker-desktop)

---

## The MangaVibe app

A normal Mac app: its own window, an icon in the menu bar, MangaVibe in the Dock. It needs macOS 11
(Big Sur) or newer, on Apple Silicon or Intel, and no administrator password.

> [!NOTE]
> **Known issue: macOS warns you the first time you open MangaVibe**, and you have to allow it in
> **System Settings → Privacy & Security** ([step 3 below](#2-install)). The only way to get rid of
> the warning is to pay Apple $99 a year for a Developer ID and have every version notarized. I won't
> pay Apple $99 a year to remove a warning, so it stays. It's one extra step, once per download;
> the app is the same either way.

### 1. Download

On the **[releases page](https://github.com/ivokolarov0/manga-vibe/releases/latest)**, under
**Assets**, download the one for your Mac (Apple menu → **About This Mac** → **Chip** or
**Processor**):

- **Apple M1, M2, M3, M4…** (Apple Silicon): **`MangaVibe-<version>-mac-arm64.dmg`**
- **Intel**: **`MangaVibe-<version>-mac-intel.dmg`**

> [!NOTE]
> **Not every release has the Apple Silicon file**, because GitHub often has no free Mac to build it
> on. If it's missing, take it from the newest one on
> [all releases](https://github.com/ivokolarov0/manga-vibe/releases) that has it.

Each is about 70 MB. To be sure the file is the one that was published, compare its checksum with
the `.sha256` file next to it: in Terminal, `shasum -a 256 ~/Downloads/MangaVibe-*.dmg`.

### 2. Install

1. Open the `.dmg` and drag **MangaVibe** onto **Applications**. Then eject the disk (the ⏏ next to
   it in Finder's sidebar) and delete the `.dmg` if you like.
2. Open MangaVibe from **Applications** (or Launchpad, or Spotlight).
3. **The first time, macOS stops it**: "Apple could not verify 'MangaVibe' is free of malware" (older
   macOS: "can't be opened because Apple cannot check it for malicious software"). macOS says this
   about apps that aren't notarized by Apple, which costs a yearly fee MangaVibe doesn't pay (see
   the note above).
   Click **Done** (or **OK**), then open **System Settings → Privacy & Security** (macOS 11–12:
   **System Preferences → Security & Privacy → General**), find *"MangaVibe" was blocked*, click
   **Open Anyway** and confirm with your password or Touch ID. macOS remembers it: you do this only
   once (and once more after downloading a new version). On macOS 14 and older, **Control-click
   MangaVibe → Open → Open** does the same.
4. **The first start asks a few things** in the MangaVibe window (there's no installer to ask them):
   - **Your manga folders**: add the folders your manga is in (**Add a folder…**). One folder per
     series inside, as on a NAS. A NAS works too, once it's mounted in Finder (`/Volumes/...`). You
     can skip this and add them later in **Settings → Library folders**.
   - **Port**: the number in MangaVibe's address (`http://localhost:8090`); change it only if another
     program uses 8090.
   - **Let phones and tablets on my network connect**: tick it to read on your phone (see
     [On your phone](#on-your-phone)).

   Click **Start MangaVibe**. The first scan starts by itself; covers and details fill in over the
   next minutes.

### Using it

- **The window** is MangaVibe; links to other sites (AniList, MangaBaka) open in your browser.
  Fullscreen in the reader takes the whole screen (macOS 12.3 or newer; before that it fills the
  window); **Esc** leaves it.
- **Closing the window keeps MangaVibe running**, so your phone can still read. The book icon in the
  menu bar (top right) has:
  - **Open MangaVibe**, **Open in browser** (`http://localhost:8090` works in any browser too)
  - **Start at login**: starts MangaVibe in the menu bar when you log in, without a window
  - **Open log folder**: for when something goes wrong
  - **Quit MangaVibe**: stops it completely (so do **⌘Q** and **Quit** in the Dock)
- **Clicking MangaVibe in the Dock**, or opening it again, brings its window back.

### On your phone

Phones and tablets reach MangaVibe through your network, so it has to allow that: tick **Let phones
and tablets on my network connect** on the first start. If the Mac's firewall is on, macOS asks once
whether to accept incoming network connections: click **Allow**.

Then see [Phone and Android app](../phone.md). You'll need the Mac's address: System Settings →
Wi-Fi → **Details** next to your network → TCP/IP → **IP address**, and the port (8090 unless you
changed it), e.g. `http://192.168.1.20:8090`.

Didn't tick it? Quit MangaVibe (menu bar icon → **Quit MangaVibe**), open
`~/Library/Application Support/MangaVibe/launcher.json` in TextEdit (in Finder: **Go → Go to
Folder…**, ⇧⌘G, and paste the path), change `"host": "127.0.0.1"` to `"host": "0.0.0.0"`, save, and
open MangaVibe again.

### Updates

MangaVibe updates itself like everywhere else: a message when a new version is out, **Update now**,
and it restarts with it. If a new version doesn't start, it goes back to the one before by itself.
Updates are kept in MangaVibe's data folder, never inside the app, so it stays as Apple checked it.

#### When a version needs a new download of the app

Once in a while a version changes the app's own frame (the Python it runs on, the window) and files
alone aren't enough. The update message then says **"This version needs a new download of the app"**
and links the release: download the new `.dmg`, quit MangaVibe, and drag MangaVibe onto Applications
again (**Replace**). Your library, progress, settings and folders are kept. macOS asks once more
whether to open it (step 3 above).

### Where things are

| What | Where |
|---|---|
| The app | `/Applications/MangaVibe.app` |
| Your MangaVibe data: database, covers, plugins, downloaded updates | `~/Library/Application Support/MangaVibe` |
| Folders, port, phones (`library_paths`, `port`, `host`) | `~/Library/Application Support/MangaVibe/launcher.json` |
| The log | `~/Library/Logs/MangaVibe/mangavibe.log` (menu bar icon → **Open log folder**; Console.app shows it too) |
| Start at login | `~/Library/LaunchAgents/io.github.ivokolarov0.mangavibe.plist` |

`~/Library` is hidden in Finder: **Go → Go to Folder…** (⇧⌘G) opens these paths. Your manga folders
are only read. MangaVibe changes them only when you ask: **Delete** (a series, a chapter or a volume), and
the **Optimize** and **Zip folders** plugins (off until you switch them on).

### Uninstall

1. Turn off **Start at login** in the menu bar icon's menu, then **Quit MangaVibe**.
2. Drag **MangaVibe** from Applications to the Trash.

That keeps your library database, progress and settings, so installing again picks up where you left
off. To remove them too, delete `~/Library/Application Support/MangaVibe`, `~/Library/Logs/MangaVibe`
and `~/Library/Caches/MangaVibe` (⇧⌘G in Finder). Your manga files are never touched.

### Moving from Docker to the app

In the Docker version: **Settings → Backup → Export**. In the app: add the same manga folders, then
**Settings → Backup → Import** that file. Progress, lists, edits and settings come along. Stop the
Docker container first if it uses port 8090, or give the app another port.

---

## Docker Desktop

MangaVibe runs in **Docker Desktop**, a free app that runs programs in their own sealed box. You set
it up once; after that MangaVibe updates itself.

### 1. Install Docker Desktop

1. Download **[Docker Desktop](https://www.docker.com/products/docker-desktop/)**. Pick **Apple
   Silicon** or **Intel** (Apple menu → **About This Mac** shows which one you have).
2. Open it and wait until it says **Engine running**. You can skip signing in.

### 2. Start MangaVibe

Open **Terminal** (Spotlight → type *Terminal*), paste this and press Enter:

```bash
docker run -d --name mangavibe --restart unless-stopped -p 8090:8090 -v "$HOME/Manga:/manga" -v "$HOME/MangaVibe:/data" ivokolarov/mangavibe:latest
```

- This expects your manga in a folder called **Manga** in your home folder. If it's somewhere else,
  change `$HOME/Manga` to that path, e.g. `/Volumes/MyDrive/Manga`.
- `$HOME/MangaVibe` is where MangaVibe keeps its own data (database, covers, plugins). It's created
  for you.
- `/manga` is mounted read-write so **Delete** can remove series and chapters you don't want. Add `:ro` after `/manga` (`...:/manga:ro`) if MangaVibe should never be able to change your files; deleting is then turned off.

### 3. Open it

Open **http://localhost:8090** in your browser. The first scan starts by itself; covers and details
fill in over the next minutes.

**Start it with the Mac:** Docker Desktop → **Settings** → **General** → turn on **Start Docker
Desktop when you sign in**. MangaVibe itself restarts with Docker.

**On your phone:** see [Phone and Android app](../phone.md). You'll need the Mac's address:
System Settings → Wi-Fi → **Details** next to your network → TCP/IP → **IP address**.

### When a version needs a new image

MangaVibe updates itself when you tap **Update now**. Once in a while a version needs a new Docker
image, and the update message says so. Your library, progress and settings are kept. In Terminal:

```bash
docker pull ivokolarov/mangavibe:latest
docker rm -f mangavibe
```

Then run the same `docker run` line from step 2 again.

## Problems?

See [Troubleshooting](../troubleshooting.md#the-mac-app) (the app) or
[Troubleshooting](../troubleshooting.md) (Docker).
