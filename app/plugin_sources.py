"""Plugin sources: lists of plugins to install with one button (Settings -> Plugins -> Get plugins).

A source is a JSON file anyone can publish (e.g. `plugins.json` in a GitHub repo):

    {"name": "My plugins",
     "plugins": [
       {"id": "tracker", "name": "Tracker", "description": "...", "category": "library",
        "repo": "owner/mangavibe-tracker", "file": "tracker.py"},
       {"id": "mcp", "name": "Remote control", "repo": "owner/manga-vibe-mcp", "folder": "mcp"}]}

- `repo` is the GitHub repo the plugin is installed (and later updated) from: its newest published
  release, like an update (app/plugin_updates.py).
- `file`: a single-file plugin, that file at the release's tag. `folder`: a folder plugin, that folder
  in the release's source zip (or the whole repo, when its __init__.py is at the top).
- `id` is the plugin's id: the download has to define a plugin with it.

MangaVibe's own source (OFFICIAL) is always listed; the owner adds others by URL. A source is given
as the JSON file's URL, or as a GitHub repo ("owner/name" or its github.com address), which means
the plugins.json at the top of its default branch.

Installing goes into the data folder's plugins/ (where updates and Reload plugins look), after the
same checks as an update: nothing of that name is there already, its permissions are shown and
approved first (all of them: it's new), and the download loads on its own and defines the plugin.
The permissions are read from the plugin's text, so none of its code runs before the owner agreed;
when they're worked out by code, the owner is asked whether it may run to say them.
"""

import json
import logging
import re
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx
from sqlalchemy.orm import Session

from app import activity, config, plugin_screenshots, plugin_updates as pu
from app.plugins import CATEGORIES, MOVED, Plugin, manager

log = logging.getLogger("mangavibe.plugin_sources")
OFFICIAL = "ivokolarov0/manga-vibe"
SOURCES_KEY = "plugin_sources"
INDEX_FILE = "plugins.json"
MAX_INDEX = 1_000_000
MAX_PLUGINS = 300
CACHE_FOR = 600  # a source is asked again after 10 minutes, or on Refresh
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*\.py$")  # the loader skips names starting _ or .
FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
transport: httpx.BaseTransport | None = None  # tests put an httpx.MockTransport here (sources that aren't on GitHub)
_cache: dict[str, dict] = {}  # url -> {"at", "name", "plugins", "error"}
_cache_lock = threading.Lock()
MOVED_EVERY = 15  # seconds between moved_loop()'s looks (at a dict in memory; GitHub only when one waits)
move_errors: dict[str, str] = {}  # plugin id -> why install_moved() couldn't install it last time


class SourceError(Exception):
    pass


# ---------------- which sources ----------------


def repo_ok(repo: str) -> bool:
    """A GitHub "owner/name": owners have no dots, and no part is "." or ".." or starts with a dot
    (it goes into api.github.com/repos/<repo>/..., with the token)."""
    if not pu.REPO_RE.match(repo or ""):
        return False
    owner, name = repo.split("/")
    return "." not in owner and not name.startswith(".")


def _raw(repo: str, rest: str) -> str:
    # GitHub names are case-insensitive: one spelling, so a source isn't listed twice
    return f"https://raw.githubusercontent.com/{repo.lower()}/{rest}"


def normalize(text: str) -> str:
    """The URL a source is read from. "owner/name" and https://github.com/owner/name mean that repo's
    plugins.json; any other http(s) address is the JSON file itself."""
    text = (text or "").strip()
    if repo_ok(text) and not text.lower().endswith(".json"):
        return _raw(text, f"HEAD/{INDEX_FILE}")
    u = urlparse(text)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise SourceError("A source is a GitHub repo (owner/name) or an address starting with https://")
    parts = [x for x in u.path.split("/") if x]
    if u.hostname in ("github.com", "www.github.com") and len(parts) == 2:
        repo = f"{parts[0]}/{parts[1].removesuffix('.git')}"
        if repo_ok(repo):
            return _raw(repo, f"HEAD/{INDEX_FILE}")
    if (
        u.hostname in ("github.com", "www.github.com")
        and len(parts) > 4
        and parts[2] == "blob"
        and repo_ok(f"{parts[0]}/{parts[1]}")
    ):
        # the page that shows the file: its raw copy is what can be read
        return _raw(f"{parts[0]}/{parts[1]}", "/".join(parts[3:]))
    if u.hostname == "raw.githubusercontent.com" and len(parts) > 3 and repo_ok(f"{parts[0]}/{parts[1]}"):
        return _raw(f"{parts[0]}/{parts[1]}", "/".join(parts[2:]))
    return text


def official_url() -> str:
    return normalize(OFFICIAL)


def _added(db: Session) -> list[str]:
    from app.db import get_setting

    return [str(x) for x in get_setting(db, SOURCES_KEY, []) or [] if isinstance(x, str)]


def urls(db: Session) -> list[str]:
    """Every source, MangaVibe's own first."""
    out = [official_url()]
    for saved in _added(db):
        try:
            u = normalize(saved)  # saved by an earlier version: the same spelling as a new one
        except SourceError:
            continue
        if u not in out:
            out.append(u)
    return out


def add(db: Session, text: str) -> str:
    """Add a source; it has to be readable and valid. Returns its URL."""
    from app.db import set_setting

    url = normalize(text)
    if url in urls(db):
        raise SourceError("That source is already listed")
    _read(db, url, refresh=True, strict=True)
    set_setting(db, SOURCES_KEY, _added(db) + [url])
    db.commit()
    return url


def remove(db: Session, url: str) -> None:
    from app.db import set_setting

    if url == official_url():
        raise SourceError("MangaVibe's own source can't be removed")
    left = [u for u in _added(db) if u != url]
    if len(left) == len(_added(db)):
        raise SourceError("That source isn't listed")
    set_setting(db, SOURCES_KEY, left)
    db.commit()
    with _cache_lock:
        _cache.pop(url, None)


# ---------------- reading a source ----------------


def _is_github(url: str) -> bool:
    return urlparse(url).hostname in ("raw.githubusercontent.com", "api.github.com")


def _github_repo(url: str) -> str:
    """The "owner/name" a GitHub address is in (raw.githubusercontent.com/owner/name/...,
    api.github.com/repos/owner/name/...), or ""."""
    u = urlparse(url)
    parts = [x for x in u.path.split("/") if x]
    if u.hostname == "api.github.com" and parts[:1] == ["repos"]:
        parts = parts[1:]
    repo = "/".join(parts[:2])
    return repo if len(parts) >= 2 and repo_ok(repo) else ""


TooBig, download = pu.TooBig, pu.download
_private: set[str] = set()  # GitHub sources that needed the token: it's sent at once next time


def _get(db: Session, url: str) -> bytes:
    # the GitHub token (for private repos) only goes to GitHub, and only when the repo needs it;
    # other hosts get a plain client
    try:
        if _is_github(url):
            data, private = pu.ask_github(db, _github_repo(url), lambda c: download(c, url, MAX_INDEX), url in _private)
            (_private.add if private else _private.discard)(url)
            return data
        with httpx.Client(
            timeout=30, follow_redirects=True, transport=transport, headers={"User-Agent": "MangaVibe-plugin-sources"}
        ) as c:
            return download(c, url, MAX_INDEX)
    except TooBig as e:
        raise SourceError("The source is too big to be a list of plugins") from e
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        hint = ". Is the address right? A private GitHub repo needs the GitHub token below." if code == 404 else ""
        raise SourceError(f"The source answered {code}{hint}") from e
    except httpx.RequestError as e:
        raise SourceError("The source can't be reached. Is the address right, and the server online?") from e


def _entry(raw: object) -> dict | None:
    """One plugin of a source, cleaned up, or None when it isn't a valid one."""
    if not isinstance(raw, dict):
        return None
    pid, repo = str(raw.get("id") or "").strip(), str(raw.get("repo") or "").strip()
    file, folder = str(raw.get("file") or "").strip(), str(raw.get("folder") or "").strip()
    if not ID_RE.match(pid) or not repo_ok(repo) or bool(file) == bool(folder):
        return None
    if (file and not FILE_RE.match(file)) or (folder and not FOLDER_RE.match(folder)):
        return None
    category = str(raw.get("category") or "").strip()
    homepage = str(raw.get("homepage") or "").strip()
    if not homepage.startswith(("https://", "http://")):
        homepage = f"https://github.com/{repo}"
    return {
        "id": pid,
        "name": str(raw.get("name") or pid).strip()[:80],
        "description": str(raw.get("description") or "").strip()[:600],
        "category": category if category in CATEGORIES else "other",
        "repo": repo,
        "file": file or None,
        "folder": folder or None,
        "homepage": homepage,
        # pictures of what it adds (#510): paths in its repo, read at the newest release's tag
        "screenshots": plugin_screenshots.clean(raw.get("screenshots")),
    }


def parse(data: bytes, strict: bool = False) -> tuple[str, list[dict]]:
    """A source's name and plugins. Invalid entries are left out (strict: the whole source is refused
    when none is valid)."""
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise SourceError("The source isn't a JSON file") from e
    if not isinstance(doc, dict) or not isinstance(doc.get("plugins"), list):
        raise SourceError('The source has no "plugins" list')
    plugins: list[dict] = []
    seen: set[str] = set()
    for raw in doc["plugins"][:MAX_PLUGINS]:
        e = _entry(raw)
        if e and e["id"] not in seen:
            seen.add(e["id"])
            plugins.append(e)
    if strict and doc["plugins"] and not plugins:
        raise SourceError('None of the source\'s plugins has an "id", a "repo" and a "file" or "folder"')
    return str(doc.get("name") or "").strip()[:80], plugins


def _read(db: Session, url: str, refresh: bool = False, strict: bool = False) -> dict:
    with _cache_lock:
        hit = _cache.get(url)
    if hit and not refresh and time.time() - hit["at"] < CACHE_FOR:
        return hit
    try:
        name, plugins = parse(_get(db, url), strict)
        out = {"at": time.time(), "name": name, "plugins": plugins, "error": None}
    except SourceError as e:
        if strict:
            raise
        # keep what was read before: a source that's down for a moment still lists its plugins
        out = {
            "at": time.time(),
            "name": hit["name"] if hit else "",
            "plugins": hit["plugins"] if hit else [],
            "error": str(e),
        }
    with _cache_lock:
        _cache[url] = out
    return out


def available(db: Session, refresh: bool = False) -> dict:
    """Every source and its plugins, with whether each is installed already."""
    installed = manager.installed()  # id -> (version, built in), never a half-done reload
    sources: list[dict] = []
    plugins: list[dict] = []
    for url in urls(db):
        s = _read(db, url, refresh)
        official = url == official_url()
        sources.append(
            {
                "url": url,
                "name": s["name"] or ("MangaVibe" if official else urlparse(url).hostname),
                "official": official,
                "error": s["error"],
                "count": len(s["plugins"]),
            }
        )
        for e in s["plugins"]:
            version, builtin = installed.get(e["id"], (None, False))
            plugins.append(
                {
                    **e,
                    "source": url,
                    "read_at": int(s["at"] * 1000),  # in its screenshots' addresses: a new list, new pictures
                    "installed": e["id"] in installed,
                    "installed_version": version,
                    "builtin": builtin,
                }
            )
    return {"sources": sources, "plugins": plugins}


# ---------------- installing ----------------


def find(db: Session, url: str, plugin_id: str) -> dict:
    """The entry of `plugin_id` in the listed source `url`. Only a listed source's own address is read,
    never the one asked with (it comes from a request)."""
    listed = next((u for u in urls(db) if u == url), None)
    if listed is None:
        raise pu.UpdateError("That source isn't listed")
    e = next((x for x in _read(db, listed)["plugins"] if x["id"] == plugin_id), None)
    if e is None:
        raise pu.UpdateError("That source doesn't list this plugin (any more). Press Refresh.")
    return e


def install(db: Session, url: str, plugin_id: str, accepted: list[str] | None = None) -> str:
    """Install a source's plugin at its repo's newest release into plugins/, reload and start it.
    Raises UpdateError (NeedsApproval for permissions the owner hasn't approved yet)."""
    with pu._lock:
        e = find(db, url, plugin_id)
        if plugin_id in manager.plugins:
            raise pu.UpdateError(f"{e['name']} is installed already")
        _check_free(e)
        repo = e["repo"]
        try:
            rel, private = pu.ask_github(
                db, repo, lambda c: pu._json(c, f"https://api.github.com/repos/{repo}/releases/latest")
            )
            tag = str(rel["tag_name"])[:50]
        except Exception as ex:
            raise pu.UpdateError(f"Could not find {e['name']}'s newest release. {pu._why(ex, repo)}") from ex
        if not pu.TAG_RE.match(tag):
            raise pu.UpdateError("The newest release's tag isn't one MangaVibe can use")
        version, private = _put_in_folder(db, e, tag, private, accepted)
        _start_again(db)
        _installed(db, plugin_id, tag, private)
        on = plugin_id in manager.plugins and plugin_id not in manager.disabled
        return f"{e['name']} {version} installed" + ("" if on else ". Switch it on to use it")


def _check_free(e: dict) -> None:
    """Raises UpdateError when the plugins folder has something by the entry's name already."""
    name = e["file"] or e["folder"]
    if (
        (config.PLUGINS_DIR / name).exists()
        or (e["folder"] and (config.PLUGINS_DIR / f"{name}.py").exists())
        or (e["file"] and (config.PLUGINS_DIR / name.removesuffix(".py")).exists())
    ):
        raise pu.UpdateError(f"plugins/{name} is there already. Remove it first, or press Reload plugins.")


def _put_in_folder(
    db: Session, e: dict, tag: str, private: bool, accepted: list[str] | None, trusted: bool = False
) -> tuple[str, bool]:
    """Download the entry's release `tag`, check it and put it in the plugins folder, without loading it yet.
    `trusted`: what its text says it uses is approved already (install_moved). Gives its version and whether
    the repo needed the token. Raises UpdateError (NeedsApproval)."""
    name, repo = e["file"] or e["folder"], e["repo"]
    q = quote(tag, safe="")
    dl = (
        f"https://api.github.com/repos/{repo}/zipball/{q}"
        if e["folder"]
        else f"https://raw.githubusercontent.com/{repo}/{q}/{quote(name)}"
    )
    try:
        data, private = pu.ask_github(
            db, repo, lambda c: download(c, dl, pu.MAX_ZIP if e["folder"] else pu.MAX_SIZE), private
        )
    except TooBig as ex:
        raise pu.UpdateError(f"The downloaded {name} is too big to be a plugin") from ex
    except Exception as ex:
        raise pu.UpdateError(f"Could not download {name} {tag}. {pu._why(ex, repo)}") from ex

    new = config.PLUGINS_DIR / ".staging" / name

    def discard() -> None:
        if new.is_dir():
            shutil.rmtree(new, ignore_errors=True)
        else:
            new.unlink(missing_ok=True)

    try:
        new.parent.mkdir(parents=True, exist_ok=True)
        discard()
        if e["folder"]:
            new.mkdir()
            pu._unpack_folder(data, name, new)
        else:
            new.write_bytes(data)
        if trusted:
            accepted = pu.declared_permissions(new, e["id"])
        version = pu.check_download(new, e["id"], e["name"], name, tag, [], accepted)
    except pu.UpdateError:
        discard()
        raise
    except Exception as ex:
        discard()
        raise pu.UpdateError(
            f"{e['name']} {tag} doesn't load, so it wasn't installed: {type(ex).__name__}: {ex}"
        ) from ex
    try:
        shutil.move(str(new), str(config.PLUGINS_DIR / name))
    except OSError as ex:
        discard()
        raise pu.UpdateError(f"Could not put {name} in the plugins folder: {ex}") from ex
    return version, private


def _start_again(db: Session) -> None:
    """Like Reload plugins: load() stops every plugin's threads and makes new objects, so every switched-on
    plugin is started again, not only a new one."""
    manager.load()
    manager.load_switches(db)
    manager.start(db)


def _installed(db: Session, plugin_id: str, tag: str, private: bool) -> None:
    pu._update_state(
        db, plugin_id, latest=tag, checked_at=time.time(), skipped=None, private=private or None, **pu.GOOD
    )


# ---------------- built-in plugins that moved to a repo of their own ----------------


def moving() -> dict[str, dict]:
    """The plugins someone had on when they stopped being built in, that aren't installed yet."""
    return {pid: m for pid, m in manager.moved.items() if "version" in m}


def install_moved(db: Session) -> list[str]:
    """Install what moving() lists, each at the release MOVED names, so an update takes no feature away. Its
    settings and data stayed in the database, and it's on as before. All are downloaded first and then loaded
    together. One that fails is left for the next try, with why in move_errors (Settings → Plugins shows it).
    Gives the ids that were installed; never raises UpdateError."""
    done: dict[str, tuple[str, bool]] = {}
    with pu._lock:
        for pid, m in moving().items():
            e = {"id": pid, "name": m["name"], "repo": m["repo"], "folder": m["folder"], "file": None}
            try:
                _check_free(e)
                _, private = _put_in_folder(db, e, m["version"], False, None, trusted=True)
            except pu.UpdateError as ex:
                move_errors[pid] = str(ex)
                log.warning("Could not install %s from its own repo: %s", pid, ex)
                continue
            move_errors.pop(pid, None)
            done[pid] = (m["version"], private)
        if done:
            _start_again(db)
            for pid, (tag, private) in done.items():
                _installed(db, pid, tag, private)
    for pid, (tag, _) in done.items():
        p = manager.plugins.get(pid)
        log.info("%s isn't built in any more: installed %s from its own repo", pid, tag)
        activity.log(
            "plugin.installed",
            p.name if p else pid,
            target=("plugin", pid),
            details={"to": p.version if p else None, "source": MOVED[pid]["url"]},
        )
    return list(done)


def moved_loop() -> None:
    """Background thread: install_moved() right after the start, and again after a failure (in a minute, then 2,
    4, ... up to an hour). It keeps looking, since restoring a backup from before a move brings one too. Not one
    of the update checks AUTO_UPDATE=0 turns off: it only asks GitHub for a plugin that was in use."""
    from app.db import SessionLocal

    failures, due = 0, 0.0
    while True:
        waiting = moving()
        if not waiting:
            failures, due = 0, 0.0
        elif time.monotonic() >= due:
            try:
                with SessionLocal() as db:
                    install_moved(db)
            except Exception:
                log.exception("Could not install the plugins that moved")
            if moving():
                due = time.monotonic() + min(60 * 2**failures, 3600)
                failures = min(failures + 1, 10)
        time.sleep(MOVED_EVERY)


# ---------------- uninstalling ----------------


def removable_path(p: Plugin) -> Path | None:
    """What uninstalling `p` deletes: its .py file or its folder, when it's one of its own right in the
    data folder's plugins/. None for a built-in plugin, a link to a folder elsewhere (a checkout), or a
    file that holds other plugins too."""
    path = manager.paths.get(p.id)
    if path is None or manager.is_builtin(p.id) or path.suffix != ".py":
        return None
    if path.name == "__init__.py":
        path = path.parent
    try:
        if path.is_symlink() or path.resolve().parent != config.PLUGINS_DIR.resolve():
            return None
    except OSError:
        return None
    if any(q != p.id and manager.paths.get(q) in (path, path / "__init__.py") for q in manager.plugins):
        return None
    return path


def uninstall(db: Session, plugin_id: str) -> str:
    """Switch the plugin off, delete its file or folder (and the copies updates kept in plugins/.backup),
    forget it was seen, and reload the plugins. Its settings and its ctx.data_dir folder (plugin-data/<id>)
    stay, for when it's installed again; the posters it set go back to the automatic one.
    Raises UpdateError, or SwitchRefused when it can't be switched off."""
    from app.db import get_setting, set_setting

    with pu._lock:
        p = manager.plugins.get(plugin_id)
        if p is None:
            raise pu.UpdateError("That plugin isn't installed")
        path = removable_path(p)
        if path is None:
            raise pu.UpdateError(
                f"MangaVibe can't uninstall {p.name}: it comes with the app, or it isn't "
                "a file or folder of its own in the plugins folder"
            )
        if plugin_id not in manager.disabled:
            manager.switch(db, plugin_id, False)
        # out of the plugins folder in one step, then deleted: a delete that stops halfway leaves
        # nothing the loader picks up (it skips folders that start with a dot)
        staging = config.PLUGINS_DIR / ".staging"
        staging.mkdir(exist_ok=True)
        gone = staging / f"{path.name}.removed"

        def delete(f: Path) -> None:
            if f.is_dir():
                shutil.rmtree(f, ignore_errors=True)
            else:
                f.unlink(missing_ok=True)

        start = f"{path.name if path.is_dir() else path.stem}-"  # its copies in plugins/.backup
        delete(gone)
        try:
            shutil.move(str(path), str(gone))
        except OSError as ex:
            raise pu.UpdateError(f"Could not delete plugins/{path.name}: {ex}") from ex
        delete(gone)
        if path.suffix == ".py":  # a file plugin's compiled copy, beside the others'
            for f in (config.PLUGINS_DIR / "__pycache__").glob(f"{path.stem}.*.pyc"):
                delete(f)
        backup = config.PLUGINS_DIR / ".backup"
        if backup.is_dir():
            for f in backup.iterdir():
                if f.name.startswith(start) and pu.VERSION_RE.match(f.name[len(start) :].removesuffix(".py")):
                    delete(f)

        # installed again later, it starts like a new plugin (enabled_by_default, never taking a job over)
        known = set(get_setting(db, "plugins_known", []) or [])
        set_setting(db, "plugins_known", sorted(known - {plugin_id}))
        set_setting(db, "plugins_disabled", sorted(set(get_setting(db, "plugins_disabled", []) or []) - {plugin_id}))
        chosen = get_setting(db, "jobs_chosen", {}) or {}
        if isinstance(chosen, dict):
            set_setting(db, "jobs_chosen", {k: v for k, v in chosen.items() if v != plugin_id})
        states = pu._states(db)
        if states.pop(plugin_id, None) is not None:
            pu._save(db, states)
        # the posters it set go back to the automatic one: nothing else could ever take them away (Plugin API 76)
        from app.api.edit import forget_plugin_posters

        forget_plugin_posters(db, plugin_id)
        db.commit()
        manager.load()
        manager.load_switches(db)
        manager.start(db)
        return f"{p.name} uninstalled"
