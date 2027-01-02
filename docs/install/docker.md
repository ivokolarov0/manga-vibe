# Install on other servers (Unraid, Portainer, Docker Compose, …)

[← Back to the README](../../README.md)

> [!CAUTION]
> **Never make MangaVibe reachable from the internet** (no port forwarding, no public reverse proxy).
> It has no login. To read away from home, use a VPN: see [Reading away from home](../away-from-home.md).

The image is [`ivokolarov/mangavibe`](https://hub.docker.com/r/ivokolarov/mangavibe), for Intel and
ARM. Give it port **8090**, auto-restart, and two folders:

| In the container | What it is | Mode |
|---|---|---|
| `/manga` | your manga folder | read-write, or read-only (`:ro`) to turn off deleting series and chapters |
| `/data` | database, covers, cache, plugins (empty to start with) | read-write |

## Docker Compose

```yaml
services:
  mangavibe:
    image: ivokolarov/mangavibe:latest
    container_name: mangavibe
    ports:
      - "8090:8090"
    volumes:
      - /path/to/manga:/manga        # add :ro to turn off deleting
      - /path/to/mangavibe-data:/data
    restart: unless-stopped
```

Then `docker compose up -d`, and open **http://\<server address\>:8090**.

## Settings (environment variables)

All optional:

| Variable | Default | What it does |
|---|---|---|
| `TZ` | `UTC` | Your time zone, e.g. `Europe/Sofia` |
| `LIBRARY_PATHS` | `/manga` | More than one library: `/manga,/manga2` (mount each one into the container) |
| `RESCAN_HOURS` | `6` | How often the whole library is scanned, for anything the folder watching missed |
| `WATCH_FOLDERS` | `1` | New and changed series show up within seconds. `poll` checks the folders every 30 seconds instead (less often when a check takes long), if changes don't show up by themselves; `0` turns it off |
| `WATCH_DELAY` | `10` | Seconds without changes in a series folder before it is scanned (so a copy can finish first) |
| `CACHE_MAX_GB` | `2` | Space for resized pages and thumbnails |
| `PUID` / `PGID` | `1000` | User the app runs as, if that user can read your manga folder |
| `AUTO_UPDATE` | `1` | `0` turns off update checks |
| `ALLOWED_HOSTS` | | Only without accounts: your own names for this server besides its IP address and home network names (`nas`, `nas.local`, `manga.home.arpa`...), e.g. `manga.example.com` behind a reverse proxy. Several: separate them with commas. `*` allows any name and isn't recommended |
| `FRAME_SITES` | | Websites that may show MangaVibe inside a page of theirs, e.g. a home dashboard at `https://home.example.com`. Several: separate them with commas. Dashboards on the same server or with a home network name (`home.local`, `dash.home.arpa`...) need nothing. `*` allows any website and isn't recommended |
| `CLEAR_LIBRARY_PASSWORD` | | Forgot a library's password: its name (or `all`) removes it on the next start. Remove the variable again afterwards |

## When a version needs a new image

MangaVibe updates itself when you tap **Update now**. Once in a while a version needs a new Docker
image, and the update message says so. Your library, progress and settings are kept:

- **Docker Compose:** `docker compose pull && docker compose up -d`
- **Unraid, Portainer and others:** pull `ivokolarov/mangavibe:latest` again and recreate the
  container with the same settings (Unraid: **Force update** on the container).

## Problems?

See [Troubleshooting](../troubleshooting.md).
