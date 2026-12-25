"""Accounts (built-in plugin): everyone logs in, and each account has its own reading progress, reading
status, favorites, Continue reading, saved searches and Settings → Reader (app/users.py). Admins manage
the app (settings, folders, metadata, plugins, deleting) and the accounts, and pick which libraries each
account sees (with the libraries plugin).

Off when MangaVibe is installed or updated; switched on in Settings → Plugins, the next page asks for the
first admin (who gets everything read so far). Switched off again, the app has one user, the owner, with
the first admin's reading.

- core.py: the accounts setting, the login cookie and AccountsGuard (every request but the login page
  needs an account)
- api.py: its API at /api/plugins/accounts/api/...
- accounts.js, *.html, accounts.css: the login, the account menu, Settings → Accounts
"""

from pathlib import Path

from app.plugins import Context, Plugin, Screenshot
from app.plugins.sdk import N_
from app.users import User

from . import api, core

HERE = Path(__file__).parent


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def _with_brand(name: str) -> str:
    """A page with the login card's top (brand.html) in it: the login, and its preview in Settings."""
    return _read(name).replace("<!-- brand.html -->", _read("brand.html"))


class Accounts(Plugin):
    id = "accounts"
    category = "system"
    name = "Accounts"
    version = "1.0"
    description = (
        "Everyone logs in; each account has its own progress, favorites, saved searches and "
        "reader settings. Admins manage the app and pick the libraries each account sees. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/login.webp",
            N_("Switched on, everyone logs in; the first account made is an admin and keeps the reading so far"),
            [{"x": 34.69, "y": 16.62, "w": 30.62, "h": 66.75}],
        ),
        Screenshot(
            "shots/accounts.webp",
            N_("Settings → Accounts: add accounts, and pick the libraries each one sees"),
            [{"x": 20.47, "y": 14.5, "w": 77.5, "h": 49.19}],
        ),
    ]
    permissions = [
        "Asks everyone to log in; adds Settings → Accounts and an account menu",
        "Keeps the accounts (password hashes) in MangaVibe's database; connects to nothing",
    ]
    enabled_by_default = False  # an update mustn't start asking everyone to log in
    router = api.router
    middleware = core.AccountsGuard
    middleware_order = 0  # before every other plugin's guard: they need to know who is asking
    js = _read("accounts.js")
    css = _read("accounts.css")
    html = {
        "topbar": (_read("menu.html"), 90),  # the account menu last, next to Settings
        "settings": _with_brand("settings.html"),
        "sheets": _with_brand("login.html"),
    }

    def find_user(self, ctx: Context, user_id: int, /) -> User | None:
        """The account with this id as a user (e.g. for an MCP key), or None once it was deleted."""
        account = core.find(core.load(ctx.db), user_id)
        return core.user_of(account) if account else None

    def list_users(self, ctx: Context, /) -> list[User]:
        """Every account (none before the first one is made)."""
        return [core.user_of(a) for a in core.load(ctx.db)["list"]]
