"""Updating plugins from their GitHub releases.

A plugin that sets `repo = "owner/name"` is updated from that repo's newest release (drafts and
pre-releases are left out), at the release's tag. The tag is the version (v1.2.0 or 1.2.0) and is
compared with the plugin's `version`.
- A single-file plugin (plugins/tracker.py): the file with the same name in the repo.
- A folder plugin (plugins/sources/): the folder with the same name in the release's source zip,
  or the whole repo when the plugin is the repo itself (an __init__.py at its top).

A private repo needs a GitHub token (Settings -> Plugins, or the GITHUB_TOKEN variable). It is sent
only to GitHub, and only for repos that need it: a repo is asked without it first, and again with it
when it answers 404 and the repo isn't public (what a private repo answers). The plugin's update
state remembers that its repo needed the token (`private`), so later requests send it at once. A
public repo gets it only to get past GitHub's request limit without a token (60 an hour from one
network), so a bad token can't break its updates (see ask_github).

A new version is never installed by itself: the daily check (or Check for updates) only looks, and
Settings shows it with Update and Skip. A skipped version isn't offered again; a newer one is.

A check that fails keeps the last good answer and is tried again sooner than a day: in an hour,
then 2, 4, ... hours. GitHub's request limit (403/429) stops the checks that would hit it (with the
token or without it: each has its own) until GitHub's reset time. Settings shows the failed check
as a red chip only when the owner has to do something (401/404: the token or the repo) or it has
failed for a day; the reason is always on the plugin's page and in the chip's tooltip.
Only plugins in the data folder's plugins/ are updated; built-in ones come with the app, and a
folder that is a link (to a checkout) is the owner's to update.

Before the new version replaces the old one, it must load on its own and define a plugin with the
same id. The old one is kept in plugins/.backup/ (the loader skips folders that start with a dot).

When the new version lists permissions the installed one doesn't, nothing is installed until the
owner approves exactly those (Update asks, then sends them back as `accepted`). They're read from the
version's text, so none of its code runs before that; when they're worked out by code, the owner is
asked whether it may run to say them (check_download, for a fresh install too).

Going back: a version in plugins/.backup/ can be put back (restore), or any published release
installed (install with `version`), with the same checks. The version that was left is skipped
when it's the newest release, so it isn't offered again until a newer one is out.
"""

import ast
import importlib.util
import io
import logging
import os
import re
import shutil
import sys
import threading
import time
import types
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy.orm import Session

from app import config
from app.plugins import Plugin, manager

log = logging.getLogger("mangavibe.plugin_updates")
CHECK_EVERY = 24 * 3600
RETRY_FIRST = 3600  # a failed check is tried again in an hour, then 2, 4, ... up to CHECK_EVERY
MAX_SIZE = 1_000_000  # a plugin is one .py file; anything bigger isn't one
MAX_ZIP = 50_000_000  # a release's source zip (the whole repo at the tag)
MAX_FOLDER = 20_000_000  # a folder plugin, unpacked
TOKEN_KEY = "plugin_github_token"
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
TAG_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,50}$")  # a release tag the owner may pick
VERSION_RE = re.compile(r"^v?\d[A-Za-z0-9_.+-]*$")  # the version in a plugins/.backup/ name
transport: httpx.BaseTransport | None = None  # tests put an httpx.MockTransport here
_lock = threading.Lock()  # one install at a time
# GitHub's request limit was reached, without the token (one for the whole network) or with it: the
# daily run doesn't ask GitHub that way before this
paused_until = 0.0
token_paused_until = 0.0


class UpdateError(Exception):
    pass


class NeedsApproval(UpdateError):
    """The new version asks for permissions the installed one didn't have."""

    def __init__(self, name: str, version: str, permissions: list[str]) -> None:
        self.permissions = permissions
        super().__init__(f"{name} {version} asks for new permissions")


def permissions_of(p_or_cls: object) -> list[str]:
    """The plugin's permissions, cleaned up: strings, trimmed, no blanks or repeats, in order."""
    raw = getattr(p_or_cls, "permissions", None) or []
    if isinstance(raw, str):
        raw = [raw]
    out: list[str] = []
    for given in raw:
        name = str(given).strip()
        if name and name not in out:
            out.append(name)
    return out


def new_permissions(old: list[str], new: Iterable[str]) -> list[str]:
    return [x for x in new if x not in old]


# ---------------- what's saved ----------------


def _states(db: Session) -> dict[str, dict]:
    from app.db import get_setting

    return get_setting(db, "plugin_updates", {}) or {}


def _save(db: Session, states: dict[str, dict]) -> None:
    from app.db import set_setting

    set_setting(db, "plugin_updates", states)
    db.commit()


def _update_state(db: Session, plugin_id: str, **values: object) -> None:
    states = _states(db)
    states[plugin_id] = {**states.get(plugin_id, {}), **values}
    _save(db, states)


# what a check that worked (or an install from GitHub) clears
GOOD = {"error": None, "needs_owner": None, "failures": None, "failed_since": None, "retry_at": None}


def skip(db: Session, plugin_id: str) -> None:
    """Stop offering the version that's out now (a newer one is offered again)."""
    _update_state(db, plugin_id, skipped=_states(db).get(plugin_id, {}).get("latest"))


def unskip(db: Session, plugin_id: str) -> None:
    _update_state(db, plugin_id, skipped=None)


# ---------------- which plugins, which versions ----------------


def path_of(p: Plugin) -> Path | None:
    """What an update replaces: the plugin's .py file, or its folder (a folder plugin). None when
    this plugin can't be updated."""
    path = manager.paths.get(p.id)
    if not p.repo or not REPO_RE.match(p.repo) or path is None or path.suffix != ".py":
        return None
    if path.name == "__init__.py":
        path = path.parent  # a folder plugin: the whole folder is replaced
    try:
        if path.resolve().parent != config.PLUGINS_DIR.resolve():
            return None  # built in, or a link to a folder elsewhere (a checkout)
    except OSError:
        return None
    return path


def version_tuple(v: object) -> tuple[int, ...]:
    """'v1.2.0' -> (1, 2, 0); '1.2' compares equal to '1.2.0'."""
    nums = [int(n) for n in re.findall(r"\d+", str(v or ""))[:4]]
    while nums and nums[-1] == 0:
        nums.pop()
    return tuple(nums)


def info(db: Session, p: Plugin) -> dict:
    """The update part of a plugin in Settings."""
    st = _states(db).get(p.id, {})
    supported = path_of(p) is not None
    latest = st.get("latest")
    newer = bool(supported and latest and version_tuple(latest) > version_tuple(p.version))
    error = st.get("error")
    # one short failure (the network not ready yet, a GitHub hiccup) isn't worth a red chip: only
    # what the owner must fix, or a check that has been failing for a day
    alert = bool(error and (st.get("needs_owner") or time.time() - (st.get("failed_since") or 0) >= CHECK_EVERY))
    return {
        "supported": supported,
        "repo": p.repo or None,
        "latest": latest,
        "url": st.get("url"),
        "checked_at": st.get("checked_at"),
        "error": error,
        "alert": alert,
        "retry_at": st.get("retry_at") if error else None,
        "available": newer,
        "skipped": newer and st.get("skipped") == latest,
        "backups": backups(p) if supported else [],
    }


# ---------------- GitHub ----------------


def token(db: Session) -> str:
    """The GitHub token for private plugin repos: the one saved in Settings, else GITHUB_TOKEN."""
    from app.db import get_setting

    return str(get_setting(db, TOKEN_KEY, "") or os.environ.get("GITHUB_TOKEN") or "").strip()


def token_source(db: Session) -> str:
    """Where the token comes from, for Settings: "settings", "env" or ""."""
    from app.db import get_setting

    if str(get_setting(db, TOKEN_KEY, "") or "").strip():
        return "settings"
    return "env" if os.environ.get("GITHUB_TOKEN", "").strip() else ""


def set_token(db: Session, value: str) -> None:
    global paused_until, token_paused_until
    from app.db import set_setting

    set_setting(db, TOKEN_KEY, (value or "").strip())
    db.commit()
    # another token is another limit, and a token gets past the limit without one
    paused_until = token_paused_until = 0.0


def _client(tok: str = "") -> httpx.Client:
    headers = {"User-Agent": "MangaVibe-plugin-updater", "Accept": "application/vnd.github+json"}
    if tok:
        # only GitHub gets it: httpx drops Authorization when a redirect leaves the host (the source
        # zip is redirected to codeload.github.com with a short-lived link of its own)
        headers["Authorization"] = f"Bearer {tok}"
    return httpx.Client(timeout=60, follow_redirects=True, transport=transport, headers=headers)


def _status(e: BaseException) -> int | None:
    return e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None


def _with_token(e: BaseException) -> bool:
    """Whether the request GitHub refused carried the token."""
    return isinstance(e, httpx.HTTPStatusError) and bool(e.response.request.headers.get("authorization"))


def _is_public(repo: str) -> bool:
    """Whether GitHub shows the repo without a token. Anything else (404, the request limit, no
    network) counts as not known to be public."""
    try:
        with _client() as c:
            return c.get(f"https://api.github.com/repos/{repo}").status_code == 200
    except httpx.HTTPError:
        return False


def ask_github[T](db: Session, repo: str, ask: Callable[[httpx.Client], T], private: bool = False) -> tuple[T, bool]:
    """Run ask(client) against GitHub for `repo`, with the token only when it's needed:
    - a public repo is asked without it, so a bad token can't break it. When that answers 404, the
      repo itself is looked at (without the token): a private one is asked again with the token,
      a public one keeps its 404 (no release, no such file) and never gets the token;
    - GitHub's request limit without a token (60 an hour from one network) is got past with the
      token, which has a limit of its own. When the token doesn't help, the limit is what's raised;
    - `private`: the repo needed the token last time, so it goes first. When the token is refused
      or can't see the repo, it's asked without it once more (it may be public now); when that
      fails too, the token's answer is raised.
    Returns (answer, whether the repo needs the token). Raises what ask raises."""
    tok = token(db)

    def run(t: str) -> T:
        with _client(t) as c:
            return ask(c)

    if private and tok:
        try:
            return run(tok), True
        except httpx.HTTPStatusError as e:
            if _status(e) not in (401, 404):
                raise
            first = e
        try:
            return run(""), False
        except httpx.HTTPStatusError:
            raise first from None  # the token's answer says what the owner can do
    try:
        return run(""), False
    except httpx.HTTPStatusError as e:
        if not tok:
            raise
        if _status(e) == 404:
            if _is_public(repo):
                raise
            return run(tok), True
        if _limit_reset(e, time.time()) is None:
            raise
        first = e
    try:
        return run(tok), False  # not known to be private: the token only got past the limit
    except httpx.HTTPStatusError:
        raise first from None


class TooBig(Exception):
    pass


def download(client: httpx.Client, url: str, limit: int) -> bytes:
    """GET url, stopping as soon as the answer passes `limit` bytes (TooBig): a host that sends
    gigabytes isn't kept in memory first. Raises httpx errors."""
    with client.stream("GET", url) as r:
        r.raise_for_status()
        if int(r.headers.get("content-length") or 0) > limit:
            raise TooBig()
        out = bytearray()
        for chunk in r.iter_bytes():
            out += chunk
            if len(out) > limit:
                raise TooBig()
        return bytes(out)


def _json(c: httpx.Client, url: str) -> Any:
    r = c.get(url)
    r.raise_for_status()
    return r.json()


def _ask[T](db: Session, p: Plugin, ask: Callable[[httpx.Client], T]) -> T:
    """ask_github for a plugin's repo, remembering in its update state whether the repo needs the
    token (`private`)."""
    private = bool(_states(db).get(p.id, {}).get("private"))
    answer, needed = ask_github(db, p.repo or "", ask, private)
    if needed != private:
        _update_state(db, p.id, private=needed or None)
    return answer


def _why(e: BaseException, repo: str | None) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        if code == 404:
            return (
                f"GitHub answered 404. Does {repo} have a published release? If the repo is "
                "private, add a GitHub token that can read it (Settings → Plugins)."
            )
        if code == 401:
            return "GitHub refused the token. Check it in Settings → Plugins."
        if code in (403, 429) and _with_token(e):
            return (
                f"GitHub answered {code} to the GitHub token: its request limit was reached, or "
                f"it may not read {repo} (an organisation may have to approve the token first)."
            )
        if code in (403, 429):
            return (
                "GitHub's request limit was reached. Without a token GitHub allows 60 requests "
                "an hour from one network; a GitHub token (Settings → Plugins) raises it."
            )
        return f"GitHub answered {code}"
    if isinstance(e, httpx.RequestError):
        return "GitHub is not reachable. Is the NAS online?"
    return f"{type(e).__name__}: {e}"


def _limit_reset(e: BaseException, now: float) -> float | None:
    """When GitHub's request limit resets (a time.time()), or None when `e` isn't the limit. GitHub
    says so in Retry-After (seconds) or X-RateLimit-Reset (a Unix time); without them, in an hour."""
    if not isinstance(e, httpx.HTTPStatusError) or e.response.status_code not in (403, 429):
        return None
    h = e.response.headers
    try:
        if h.get("retry-after"):
            return now + max(0, int(h["retry-after"]))
        if h.get("x-ratelimit-reset"):
            return max(now, float(h["x-ratelimit-reset"]))
    except ValueError:
        pass
    return now + RETRY_FIRST


def check(db: Session, p: Plugin) -> bool:
    """Ask GitHub for the plugin's newest release and save the answer. Never raises. Returns
    whether it worked. A failure keeps the last good answer (`latest`, `checked_at`) and says when
    to try again (`retry_at`); GitHub's request limit also pauses the daily run's requests without
    the token (`paused_until`) or with it (`token_paused_until`): each has a limit of its own."""
    global paused_until, token_paused_until
    now = time.time()
    try:
        rel = _ask(db, p, lambda c: _json(c, f"https://api.github.com/repos/{p.repo}/releases/latest"))
        latest = str(rel["tag_name"])[:50]
    except Exception as e:
        # a traceback for what isn't GitHub's answer or the network (a missing file, a bug)
        log.warning("Could not check %s for updates: %s", p.id, e, exc_info=not isinstance(e, httpx.HTTPError))
        st = _states(db).get(p.id, {})
        failures = int(st.get("failures") or 0) + 1
        reset = _limit_reset(e, now)
        if reset and _with_token(e):
            token_paused_until = max(token_paused_until, reset)
        elif reset:
            paused_until = max(paused_until, reset)
        _update_state(
            db,
            p.id,
            error=f"Could not check for updates. {_why(e, p.repo)}",
            needs_owner=_status(e) in (401, 404),
            failures=failures,
            failed_since=st.get("failed_since") or now,
            retry_at=reset or now + min(RETRY_FIRST * 2 ** min(failures - 1, 10), CHECK_EVERY),
        )
        return False
    _update_state(db, p.id, latest=latest, url=rel.get("html_url"), checked_at=now, **GOOD)
    return True


# ---------------- install ----------------

type Found = list[tuple[str, str, list[str]]]  # [(id, version, permissions)] of the plugins a module defines


def _found(module: types.ModuleType, name: str) -> Found:
    return [
        (cls.id, cls.version, permissions_of(cls))
        for cls in vars(module).values()
        if isinstance(cls, type) and issubclass(cls, Plugin) and cls is not Plugin and cls.__module__ == name
    ]


def _plugins_in(file: Path) -> Found:
    """Load a downloaded file on its own: [(id, version, permissions)] of the plugins it defines."""
    name = f"mangavibe_plugin_update_check_{file.stem}"
    try:
        # compiled from the text itself: a cached .pyc of an earlier download with the same size
        # and time could otherwise be used instead
        module = types.ModuleType(name)
        module.__file__ = str(file)
        sys.modules[name] = module
        exec(compile(file.read_bytes(), str(file), "exec"), module.__dict__)
        return _found(module, name)
    finally:
        sys.modules.pop(name, None)


def _plugins_in_folder(folder: Path) -> Found:
    """Load a downloaded folder plugin on its own (with its own modules, under a name of its own):
    [(id, version, permissions)] of the plugins it defines."""
    name = f"mangavibe_plugin_update_check_{folder.name}"
    try:
        spec = importlib.util.spec_from_file_location(
            name, folder / "__init__.py", submodule_search_locations=[str(folder)]
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"Can't load {folder}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return _found(module, name)
    finally:
        for m in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
            del sys.modules[m]
        for cache in folder.rglob("__pycache__"):
            shutil.rmtree(cache, ignore_errors=True)


# asked for when a plugin's permissions can't be read from its text (worked out by its code)
UNREADABLE = "Runs its own code to say what it uses: MangaVibe can't read that before it runs"


def _class_values(node: ast.ClassDef) -> dict[str, ast.expr]:
    """What a class's body gives its names: `id = ...`, `permissions = [...]`."""
    values: dict[str, ast.expr] = {}
    for st in node.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1:
            target, value = st.targets[0], st.value
        elif isinstance(st, ast.AnnAssign) and st.value is not None:
            target, value = st.target, st.value
        else:
            continue
        if isinstance(target, ast.Name):
            values[target.id] = value
    return values


def _written_permissions(values: dict[str, ast.expr]) -> list[str] | None:
    if "permissions" not in values:
        return []
    try:
        raw = ast.literal_eval(values["permissions"])
    except ValueError:
        return None
    return permissions_of(type("P", (), {"permissions": raw}))


def declared_permissions(path: Path, plugin_id: str) -> list[str] | None:
    """The permissions of the plugin `plugin_id` as written in its files (a .py, or a folder's .py
    files), read without running anything: the class whose `id = "<plugin_id>"` and its
    `permissions = [...]` ([] when it has none). When no class has that id but one gets its id from code
    (`id = api.PLUGIN_ID`) and lists permissions, those. None when they can't be read that way."""
    files = sorted(path.rglob("*.py")) if path.is_dir() else [path]
    likely: list[list[str] | None] = []
    for f in files:
        try:
            tree = ast.parse(f.read_bytes(), str(f))
        except SyntaxError as ex:
            raise UpdateError(f"{f.name} doesn't load, so it wasn't installed: SyntaxError: {ex.msg}") from ex
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            values = _class_values(node)
            pid = values.get("id")
            if isinstance(pid, ast.Constant):
                if pid.value == plugin_id:
                    return _written_permissions(values)
            elif pid is not None and "permissions" in values:
                likely.append(_written_permissions(values))
    return likely[0] if len(likely) == 1 else None


def _approved(p: Plugin, path: Path) -> list[str]:
    """What the owner agreed to with the installed version: its permissions, and that it runs to say them when
    its own text doesn't."""
    try:
        written = declared_permissions(path, p.id)
    except UpdateError:  # edited by hand since it was loaded
        written = []
    return permissions_of(p) + ([UNREADABLE] if written is None else [])


def check_download(
    new: Path, plugin_id: str, name: str, what: str, label: str, had: list[str], accepted: list[str] | None
) -> str:
    """Check a downloaded plugin (a .py file or a folder) before it's put in, and give its version. None of its
    code runs before the owner agreed to what its text says it uses, apart from what they agreed to already
    (`had`). Then it must load on its own, define the plugin, and not say more than its text did. Raises
    UpdateError (NeedsApproval), or whatever its code raises."""

    def ask(perms: list[str]) -> None:
        added = new_permissions(had, perms)
        if any(x not in (accepted or []) for x in added):
            raise NeedsApproval(name, label, added)

    written = declared_permissions(new, plugin_id)
    ask([UNREADABLE] if written is None else written)
    found = _plugins_in_folder(new) if new.is_dir() else _plugins_in(new)
    match = next(((v, perms) for pid, v, perms in found if pid == plugin_id), None)
    if match is None:
        raise UpdateError(f"{what} {label} has no plugin '{plugin_id}', so it wasn't installed")
    version, perms = match
    ask(perms)
    return version


def _unpack_folder(data: bytes, folder_name: str, dest: Path) -> None:
    """Unpack a folder plugin from a GitHub source zip (one top folder, the repo at the tag) into
    `dest`: the folder named like the installed one, or the whole repo when the plugin is the repo
    itself. Dot-files and __pycache__ are left out."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise UpdateError("The release's download isn't a zip file") from e
    with zf:
        names = set(zf.namelist())
        tops = {n.split("/", 1)[0] for n in names if n.strip("/")}
        if len(tops) != 1:
            raise UpdateError("The release's download isn't a GitHub source zip")
        top = tops.pop()
        prefix = next((pre for pre in (f"{top}/{folder_name}/", f"{top}/") if f"{pre}__init__.py" in names), None)
        if prefix is None:
            raise UpdateError(f"The release has no {folder_name}/ folder with an __init__.py")
        total = 0
        for info in zf.infolist():
            if info.is_dir() or not info.filename.startswith(prefix):
                continue
            rel = PurePosixPath(info.filename[len(prefix) :])
            parts = rel.parts
            if (
                not parts
                or rel.is_absolute()
                or any(
                    x in ("", "..") or x.startswith(".") or x == "__pycache__" or "\\" in x or ":" in x for x in parts
                )
            ):
                continue  # dot-files (.github, .gitignore), caches, and anything leaving the folder
            total += info.file_size
            if total > MAX_FOLDER:
                raise UpdateError(f"The release's {folder_name}/ folder is too big to be a plugin")
            target = dest.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def _swap_folder(new: Path, path: Path, backup: Path, staging: Path) -> None:
    """Put the new folder in the old one's place. The old one is copied to `backup` first, and put
    back if the new one can't be moved in. Links are copied as links: one that points nowhere (left
    in the folder by hand) would otherwise stop the update."""
    shutil.rmtree(backup, ignore_errors=True)
    shutil.copytree(path, backup, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    old = staging / f"{path.name}.old"
    shutil.rmtree(old, ignore_errors=True)
    os.replace(path, old)
    try:
        os.replace(new, path)
    except OSError:
        os.replace(old, path)
        raise
    shutil.rmtree(old, ignore_errors=True)


def reload_plugins(db: Session) -> None:
    from app.db import get_setting

    manager.load()
    manager.disabled = set(get_setting(db, "plugins_disabled", []) or [])


def _plugin(plugin_id: str) -> tuple[Plugin, Path]:
    p = manager.plugins.get(plugin_id)
    path = path_of(p) if p else None
    if p is None or path is None:
        raise UpdateError("MangaVibe can't update this plugin")
    return p, path


def _what(path: Path) -> str:
    return f"{path.name}/" if path.is_dir() else path.name


def _fetch(db: Session, p: Plugin, path: Path, tag: str) -> bytes:
    """The plugin's file (or the release's source zip, for a folder plugin) at a tag."""
    folder = path.is_dir()
    q = quote(tag, safe="")
    url = (
        f"https://api.github.com/repos/{p.repo}/zipball/{q}"
        if folder
        else f"https://raw.githubusercontent.com/{p.repo}/{q}/{quote(path.name)}"
    )
    try:
        return _ask(db, p, lambda c: download(c, url, MAX_ZIP if folder else MAX_SIZE))
    except TooBig as e:
        raise UpdateError(f"The downloaded {_what(path)} is too big to be a plugin") from e
    except Exception as e:
        raise UpdateError(f"Could not download {_what(path)} {tag}. {_why(e, p.repo)}") from e


def _put_in(
    db: Session, p: Plugin, path: Path, fill: Callable[[Path], None], label: str, accepted: list[str] | None
) -> tuple[str, str]:
    """Write a version into plugins/.staging (fill(new) does it), check that it asks for no unapproved
    permissions, loads on its own and defines the same plugin, then swap it in (the installed
    one is kept in plugins/.backup/) and reload the plugins. Returns (old version, new version)."""
    folder, what = path.is_dir(), _what(path)
    staging = config.PLUGINS_DIR / ".staging"
    staging.mkdir(exist_ok=True)
    new = staging / path.name

    def discard() -> None:
        if new.is_dir():
            shutil.rmtree(new, ignore_errors=True)
        else:
            new.unlink(missing_ok=True)

    discard()  # left over from an update that was cut off
    try:
        fill(new)
        new_version = check_download(new, p.id, p.name, what, label, _approved(p, path), accepted)
    except UpdateError:
        discard()
        raise
    except Exception as e:
        discard()
        raise UpdateError(f"{p.name} {label} doesn't load, so it wasn't installed: {type(e).__name__}: {e}") from e

    backup = config.PLUGINS_DIR / ".backup"
    backup.mkdir(exist_ok=True)
    old_version = p.version
    if folder:
        try:
            _swap_folder(new, path, backup / f"{path.name}-{old_version}", staging)
        except OSError as e:
            discard()
            raise UpdateError(f"Could not replace the {what} folder, so nothing changed: {e}") from e
    else:
        shutil.copy2(path, backup / f"{path.stem}-{old_version}.py")
        os.replace(new, path)
        Path(importlib.util.cache_from_source(str(path))).unlink(missing_ok=True)  # see _plugins_in
    reload_plugins(db)
    return old_version, new_version


def _done(db: Session, p: Plugin, old_version: str, new_version: str) -> str:
    """Save the state after a version went in, and say what happened. Going back skips the version
    that was left (when it's the newest release), so the daily check doesn't offer it again."""
    if version_tuple(new_version) >= version_tuple(old_version):
        _update_state(db, p.id, skipped=None, **GOOD)
        log.info("Plugin %s updated from %s to %s", p.id, old_version, new_version)
        return f"{p.name} updated from {old_version} to {new_version}"
    latest = _states(db).get(p.id, {}).get("latest")
    left = {"skipped": latest} if latest and version_tuple(latest) <= version_tuple(old_version) else {}
    _update_state(db, p.id, **GOOD, **left)
    log.info("Plugin %s went back from %s to %s", p.id, old_version, new_version)
    return f"{p.name} went back from {old_version} to {new_version}"


def install(db: Session, plugin_id: str, accepted: list[str] | None = None, version: str | None = None) -> str:
    """Download the newest release (or the release tagged `version`, older ones too), check it, swap
    it in and reload the plugins. `accepted` is the list of new permissions the owner approved.
    Returns a message; raises UpdateError (NeedsApproval for unapproved new permissions) when
    nothing was changed."""
    with _lock:
        p, path = _plugin(plugin_id)
        if version is None:
            version = _states(db).get(p.id, {}).get("latest")
            if not version or version_tuple(version) <= version_tuple(p.version):
                raise UpdateError(f"{p.name} is up to date. Press Check for updates to look again.")
        elif not TAG_RE.match(version):
            raise UpdateError("That isn't a release's tag")
        elif version_tuple(version) == version_tuple(p.version):
            raise UpdateError(f"{p.name} {p.version} is the version installed")
        data = _fetch(db, p, path, version)

        def fill(new: Path) -> None:
            if path.is_dir():
                new.mkdir()
                _unpack_folder(data, path.name, new)
            else:
                new.write_bytes(data)

        return _done(db, p, *_put_in(db, p, path, fill, version, accepted))


def _backup_of(path: Path, version: str) -> Path:
    d = config.PLUGINS_DIR / ".backup"
    return d / f"{path.name}-{version}" if path.is_dir() else d / f"{path.stem}-{version}.py"


def backups(p: Plugin) -> list[str]:
    """Versions of the plugin kept in plugins/.backup/ (by updates), newest first, without the one
    installed."""
    path = path_of(p)
    d = config.PLUGINS_DIR / ".backup"
    if path is None or not d.is_dir():
        return []
    folder = path.is_dir()
    start = f"{path.name if folder else path.stem}-"
    out: list[str] = []
    for f in d.iterdir():
        if f.is_dir() != folder or (not folder and f.suffix != ".py"):
            continue
        name = f.name if folder else f.stem
        v = name[len(start) :] if name.startswith(start) else ""
        if (
            VERSION_RE.match(v)
            and version_tuple(v) != version_tuple(p.version)
            and v not in out
            and _backup_of(path, v) == f
        ):
            out.append(v)
    return sorted(out, key=version_tuple, reverse=True)


def restore(db: Session, plugin_id: str, version: str, accepted: list[str] | None = None) -> str:
    """Put back a version kept in plugins/.backup/, with the same checks as an update."""
    with _lock:
        p, path = _plugin(plugin_id)
        if version not in backups(p):
            raise UpdateError(f"There's no copy of {p.name} {version} in plugins/.backup")
        src = _backup_of(path, version)

        def fill(new: Path) -> None:
            if path.is_dir():
                shutil.copytree(src, new, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(src, new)

        return _done(db, p, *_put_in(db, p, path, fill, version, accepted))


def releases(db: Session, p: Plugin) -> list[dict]:
    """The plugin's published releases (no drafts or pre-releases), newest first:
    [{version, date, url}]. Raises UpdateError."""
    if path_of(p) is None:
        raise UpdateError("MangaVibe can't update this plugin")
    try:
        rels = _ask(db, p, lambda c: _json(c, f"https://api.github.com/repos/{p.repo}/releases?per_page=30"))
    except Exception as e:
        raise UpdateError(f"Could not list the releases. {_why(e, p.repo)}") from e
    return [
        {"version": str(x["tag_name"])[:50], "date": x.get("published_at"), "url": x.get("html_url")}
        for x in rels
        if not x.get("draft") and not x.get("prerelease") and TAG_RE.match(str(x["tag_name"]))
    ]


# ---------------- daily ----------------


def _due(st: dict, now: float) -> bool:
    if st.get("error"):  # failed last time: at its retry time (an older saved failure has none: now)
        return now >= (st.get("retry_at") or 0)
    return now - (st.get("checked_at") or 0) >= CHECK_EVERY


def run_daily(db: Session) -> None:
    """Check each updatable plugin, once a day each (sooner after a failure). Only looks:
    installing is always a button. GitHub's request limit skips the plugins whose checks would fail
    the same way: those of private repos (asked with the token) and public ones (asked without it,
    or with the token once that limit is reached) each have their own."""
    has_token = bool(token(db))
    for p in list(manager.plugins.values()):
        now = time.time()
        without_ok = now >= paused_until
        with_ok = has_token and now >= token_paused_until
        if not (without_ok or with_ok):
            return
        st = _states(db).get(p.id, {})
        can = with_ok if st.get("private") and has_token else without_ok or with_ok
        if can and path_of(p) is not None and _due(st, now):
            check(db, p)


def daily_loop() -> None:
    """Background thread. Follows Settings -> Updates "Check for updates every day"."""
    from app import db as database, update_notices

    time.sleep(90)  # after the app's own update check
    while True:
        try:
            with database.SessionLocal() as s:
                if database.get_setting(s, "auto_update", True):
                    run_daily(s)
                    update_notices.sync_plugins(s)  # the admins' "N plugin updates" notification
        except Exception:
            log.exception("Plugin update check failed")
        time.sleep(3600)
