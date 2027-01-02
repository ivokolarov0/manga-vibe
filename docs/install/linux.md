# Install on Linux

[← Back to the README](../../README.md)

> [!CAUTION]
> **Never make MangaVibe reachable from the internet** (no port forwarding, no public reverse proxy).
> It has no login. To read away from home, use a VPN: see [Reading away from home](../away-from-home.md).

There are two ways. **Docker** is the usual one on Linux, and the only one on a NAS or a server you
reach over SSH. **The MangaVibe app** is for a desktop (or a Raspberry Pi) without Docker: one file
to download, its own window and tray icon, no root needed.

- [Docker](#docker) (servers, NAS, anyone who already uses Docker)
- [The MangaVibe app](#the-mangavibe-app) (AppImage or tarball, for desktops)
- [Without a desktop: the app as a service](#without-a-desktop-the-app-as-a-service)

---

## Docker

### 1. Install Docker

Skip this if you already have Docker:

```bash
curl -fsSL https://get.docker.com | sudo sh
```

### 2. Start MangaVibe

Change `$HOME/Manga` if your manga is somewhere else:

```bash
sudo docker run -d --name mangavibe --restart unless-stopped -p 8090:8090 -v "$HOME/Manga:/manga" -v "$HOME/mangavibe-data:/data" ivokolarov/mangavibe:latest
```

- `$HOME/mangavibe-data` is where MangaVibe keeps its own data (database, covers, plugins).
- `/manga` is mounted read-write so **Delete** can remove series and chapters you don't want. Add `:ro` after `/manga` (`...:/manga:ro`) if MangaVibe should never be able to change your files; deleting is then turned off.

Prefer Docker Compose, or want to change the time zone or add a second library? See
[Other servers and Docker Compose](docker.md).

### 3. Open it

Open **http://localhost:8090**. The first scan starts by itself; covers and details fill in over the
next minutes. MangaVibe starts by itself after a reboot.

**On your phone:** see [Phone and Android app](../phone.md). The computer's address is shown by
`hostname -I` (the first one).

### When a version needs a new image

MangaVibe updates itself when you tap **Update now**. Once in a while a version needs a new Docker
image, and the update message says so. Your library, progress and settings are kept:

```bash
sudo docker pull ivokolarov/mangavibe:latest
sudo docker rm -f mangavibe
```

Then run the same `docker run` line from step 2 again.

---

## The MangaVibe app

MangaVibe as a normal desktop app: its own window, an icon in the tray, an entry in the applications
menu. One download works on every distribution (Ubuntu, Debian, Fedora, Mint, Arch, openSUSE, Pop!_OS,
Raspberry Pi OS…): it brings its own Python and everything else, and takes only the window's parts
from your system.

**What it needs:** a 64-bit system, on a PC (x86_64) or an ARM board like a Raspberry Pi 4 or 5
(aarch64; Raspberry Pi OS must be the 64-bit one). Alpine and other musl-based systems can't run it;
use Docker there.

### 1. Download

On the **[releases page](https://github.com/ivokolarov0/manga-vibe/releases/latest)**, under
**Assets**, download one of these (`uname -m` in a terminal tells which processor you have):

| | PC (x86_64) | Raspberry Pi, ARM (aarch64) |
|---|---|---|
| **AppImage**: one file, runs from anywhere | `MangaVibe-<version>-x86_64.AppImage` | `MangaVibe-<version>-aarch64.AppImage` |
| **Tarball**: installs into your home folder | `MangaVibe-<version>-linux-x86_64.tar.gz` | `MangaVibe-<version>-linux-aarch64.tar.gz` |

Each is about 110–125 MB. Not sure? Take the AppImage. To be sure a file is the one that was published,
download its `.sha256` file too and check it: `cd ~/Downloads && sha256sum -c MangaVibe-*.sha256`
(each line should end in **OK**).

### 2. Install

In these commands, put the name of the file you downloaded, e.g. `MangaVibe-3.20.0-x86_64.AppImage`.

**The AppImage:** put it where it should stay (e.g. `~/Applications`), make it runnable and start it:

```bash
cd ~/Applications
chmod +x MangaVibe-3.20.0-x86_64.AppImage
./MangaVibe-3.20.0-x86_64.AppImage
```

(Or in your file manager: right-click → **Properties** → **Permissions** → **Allow executing file as
program**, then double-click it.) The first start offers to add MangaVibe to your applications menu.

**The tarball:** unpack it and run its `install.sh`, as yourself (no `sudo`):

```bash
cd ~/Downloads
tar -xzf MangaVibe-3.20.0-linux-x86_64.tar.gz
./MangaVibe/install.sh
```

It copies MangaVibe to `~/.local/opt/MangaVibe`, adds it to the applications menu and makes the
command `mangavibe` (in `~/.local/bin`). The unpacked folder can be deleted afterwards.

### 3. The first start

MangaVibe asks a few things in its window:

- **Your manga folders**: add the folders your manga is in (**Add a folder…**). One folder per
  series inside, as on a NAS. A NAS works too, once it's mounted (e.g. in `/mnt` or under
  `/run/media`). You can skip this and add them later in **Settings → Library folders**.
- **Port**: the number in MangaVibe's address (`http://localhost:8090`); change it only if another
  program uses 8090.
- **Let phones and tablets on my network connect**: tick it to read on your phone (see
  [On your phone](#on-your-phone)).
- **Add MangaVibe to the applications menu** (the AppImage only).

Click **Start MangaVibe**. The first scan starts by itself; covers and details fill in over the next
minutes.

**Without a window** (see below) nothing is asked: MangaVibe opens in the browser with the
defaults, the `Manga` folder in your home folder, port 8090, this computer only. Add or change the
folders in **Settings → Library folders**. For the port and phones, quit MangaVibe and create the file
`~/.local/share/mangavibe/launcher.json` with, for example:

```json
{"port": 8090, "host": "0.0.0.0"}
```

(`"host": "0.0.0.0"` lets phones and tablets connect, `"127.0.0.1"` only this computer.)

### The window and the tray icon

MangaVibe uses your desktop's own parts for these, so it stays small. Most desktops have them; when
one is missing, MangaVibe still works:

- **The window** needs WebKitGTK. Without it, MangaVibe opens in your browser instead, which works
  just as well. To get the window:
  - Debian, Ubuntu, Mint, Pop!_OS, Raspberry Pi OS: `sudo apt install gir1.2-webkit2-4.1`
  - Fedora: `sudo dnf install webkit2gtk4.1`
  - Arch, Manjaro: `sudo pacman -S webkit2gtk-4.1`
  - openSUSE: `sudo zypper install typelib-1_0-WebKit2-4_1`

  The window needs Ubuntu 22.04, Debian 12, Fedora 36 or newer (or as new: Mint 21, Pop!_OS 22.04,
  a current Arch or openSUSE Tumbleweed). Older systems get the browser.
- **The tray icon** needs an AppIndicator library, and a desktop that shows such icons: KDE, Cinnamon,
  XFCE, Budgie, MATE and Ubuntu's GNOME do. On other GNOME desktops (Fedora's, Debian's) install the
  **AppIndicator and KStatusNotifierItem Support** extension. The library:
  - Debian, Ubuntu, Mint, Pop!_OS, Raspberry Pi OS: `sudo apt install gir1.2-ayatanaappindicator3-0.1`
  - Fedora: `sudo dnf install libayatana-appindicator-gtk3`
  - Arch, Manjaro: `sudo pacman -S libayatana-appindicator`

  Without a tray icon, **closing the window quits MangaVibe** (like most Linux apps). With one,
  closing the window keeps MangaVibe running so your phone can still read, and the icon's menu has:
  - **Open MangaVibe**, **Open in browser** (`http://localhost:8090` works in any browser too)
  - **Start at login**: starts MangaVibe in the tray when you log in, without a window
  - **Open log folder**: for when something goes wrong
  - **Quit MangaVibe**: stops it completely

Starting MangaVibe again while it runs brings its window back. Links to other sites (AniList,
MangaBaka) open in your browser; fullscreen in the reader takes the whole screen, **Esc** leaves it.

### On your phone

Phones and tablets reach MangaVibe through your network, so it has to allow that: tick **Let phones
and tablets on my network connect** on the first start. If your system has a firewall on, open the
port: `sudo ufw allow 8090/tcp` (Ubuntu, Mint) or
`sudo firewall-cmd --permanent --add-port=8090/tcp && sudo firewall-cmd --reload` (Fedora, openSUSE).

Then see [Phone and Android app](../phone.md). The computer's address is shown by `hostname -I` (the
first one), e.g. `http://192.168.1.20:8090`.

Didn't tick it? Quit MangaVibe, open `~/.local/share/mangavibe/launcher.json` in a text editor,
change `"host": "127.0.0.1"` to `"host": "0.0.0.0"`, save, and start MangaVibe again. No such file
(MangaVibe started without a window)? Create it with `{"host": "0.0.0.0"}` in it.

### Updates

MangaVibe updates itself like everywhere else: a message when a new version is out, **Update now**,
and it restarts with it. If a new version doesn't start, it goes back to the one before by itself.
Updates are kept in MangaVibe's data folder, never in the AppImage or the installed folder.

#### When a version needs a new download of the app

Once in a while a version changes the app's own frame (the Python it runs on, the window) and files
alone aren't enough. The update message then says **"This version needs a new download of the app"**
and links the release. Your library, progress, settings and folders are kept:

- **The AppImage:** download the new one, quit MangaVibe, and put the new file where the old one was
  (delete the old one). Started from another place, MangaVibe moves its menu and Start at login
  entries there by itself.
- **The tarball:** download and unpack the new one and run its `install.sh` again. It stops the running
  MangaVibe first; start it again afterwards.

### Where things are

| What | Where |
|---|---|
| The app | The AppImage where you put it; from the tarball, `~/.local/opt/MangaVibe` |
| Your MangaVibe data: database, covers, plugins, downloaded updates | `~/.local/share/mangavibe` |
| Folders, port, phones (`library_paths`, `port`, `host`) | `~/.local/share/mangavibe/launcher.json` |
| The log | `~/.local/share/mangavibe/logs/mangavibe.log` (tray icon → **Open log folder**) |
| The menu entry and its icon | `~/.local/share/applications/mangavibe.desktop`, `~/.local/share/icons/hicolor/512x512/apps/mangavibe.png` |
| Start at login | `~/.config/autostart/mangavibe.desktop` |

(If you set `XDG_DATA_HOME` or `XDG_CONFIG_HOME`, they're there instead of `~/.local/share` and
`~/.config`.) Your manga folders are only read. MangaVibe changes them only when you ask: **Delete
series**, and the **Optimize** and **Zip folders** plugins (off until you switch them on).

### Uninstall

1. Turn off **Start at login** in the tray icon's menu, then **Quit MangaVibe**.
2. **The tarball:** `~/.local/opt/MangaVibe/install.sh --uninstall` (it removes the app, its menu entry
   and the `mangavibe` command). **The AppImage:** delete the file, and if you added it to the menu,
   `~/.local/share/applications/mangavibe.desktop` and the icon (see the table above).

That keeps your library database, progress and settings, so installing again picks up where you left
off. To remove them too, delete `~/.local/share/mangavibe`. Your manga files are never touched.

### Moving from Docker to the app

In the Docker version: **Settings → Backup → Export**. In the app: add the same manga folders, then
**Settings → Backup → Import** that file. Progress, lists, edits and settings come along. Stop the
Docker container first if it uses port 8090, or give the app another port.

---

## Without a desktop: the app as a service

On a home server or a Raspberry Pi without a screen, Docker is the usual choice. Without Docker, the
app (the tarball) runs as a service of your own user that starts with the computer:

1. Install the tarball as above (`install.sh` works over SSH; the menu entry just goes unused).
2. Create `~/.config/systemd/user/mangavibe.service` with your manga folder in it:

   ```ini
   [Unit]
   Description=MangaVibe

   [Service]
   ExecStart=%h/.local/opt/MangaVibe/mangavibe --headless
   Environment=LIBRARY_PATHS=/srv/manga
   Environment=HOST=0.0.0.0
   Restart=on-failure
   # the launcher stops MangaVibe the clean way itself: only it gets the stop signal
   KillMode=mixed
   TimeoutStopSec=30

   [Install]
   WantedBy=default.target
   ```

   `LIBRARY_PATHS` takes several folders separated by commas; `HOST=0.0.0.0` lets other devices
   connect (leave it out for this computer only); `PORT=8091` changes the port. A folder on a NAS
   share must be mounted by the system at boot (in `/etc/fstab`): a service of your user can't wait
   for it.
3. Start it, and keep it running when you're not logged in:

   ```bash
   systemctl --user daemon-reload
   systemctl --user enable --now mangavibe
   sudo loginctl enable-linger "$USER"
   ```

`systemctl --user status mangavibe` shows whether it runs; its log is the same file as above (and
`journalctl --user -u mangavibe`). Updates work as on a desktop: **Update now** in MangaVibe. A new
download's `install.sh` stops the service's MangaVibe; afterwards, `systemctl --user start mangavibe`.

## Problems?

See [Troubleshooting](../troubleshooting.md#the-linux-app) (the app) or
[Troubleshooting](../troubleshooting.md) (Docker).
