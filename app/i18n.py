"""The app in other languages (issue #263): gettext .po files, read by the app itself.

- app/web/i18n/messages.pot is the template: every text the app shows, in English. It's made from the
  code by `python -m app.i18n` (below), never by hand.
- The app itself is only English. The other languages come from language plugins (Plugin API 94): a folder
  plugin that names them in `languages` and has i18n/<lang>.po for each, with every English text (msgid) and
  its translation (msgstr). Bulgarian, German and Japanese are in the official one,
  ivokolarov0/manga-vibe-ext-languages. `python -m app.i18n <its i18n folder>` adds the app's new texts to its
  files, empty, for a translator to fill in. A text without a translation is shown in English, so a half-done
  language still works. Below, "the language's file" is this one.
- Any folder plugin can ship its own texts: i18n/<lang>.po next to its __init__.py (Plugin API 27). They
  are added to the language's, for the texts its file doesn't translate; they add no language.
- The owner's own, in the data folder: translations/<lang>.po (config.TRANSLATIONS_DIR, #508), kept across
  updates and in backups. A language there isn't yet (fr.po) is added to the ones there are; one there is
  (de.po) is laid over the language's file: its translations win, a text it leaves empty keeps the other's. So
  the order is the owner's file, the language's, then the plugins'. The plural rule is the language's file's
  when there is one (another rule would break its plural forms), else the owner's. Settings → Display has a
  template to start from (template()).

Texts are marked in the code with
- t("Saved") and tn("{n} series", "{n} series", n): in Jinja templates (the page is drawn in the
  reader's language) and in the browser (common.js; the page carries its language's texts);
- N_("Display") in Python, for a text that's translated where it's shown (e.g. a Settings page's label).

Placeholders are {name}: t("Scanning {done} of {total}", done=3, total=9) (in JS, a second argument:
t("…", { done, total })). tn() gives {n} too. A translation must keep the msgid's placeholders.
Plurals follow the .po file's Plural-Forms header, so languages with more than two forms work.

The language of a page: the person's setting (Settings → Display → Language), else the first of the
browser's languages (Accept-Language) that the app has, else English.
"""

import gettext as gettext_lib
import re
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING

from app import config

if TYPE_CHECKING:
    from app.plugins import Plugin

SOURCE = "en"  # the language the code is written in: msgids are English
I18N_DIR = config.WEB_DIR / "i18n"
POT = I18N_DIR / "messages.pot"
DEFAULT_PLURAL = "nplurals=2; plural=(n != 1);"

_lang: ContextVar["str | Lazy"] = ContextVar("mangavibe_lang", default=SOURCE)
PLACEHOLDER = re.compile(r"\{(\w+)\}")
# a .po file's name that is a language code (BCP 47: a language, then a script, region or variant): fr, pt-BR,
# pt_BR, zh-Hant, es-419. Anything else in the folders is left out: the code becomes the page's <html lang> and
# the browser's Intl locale, which refuses a malformed one (and the page's scripts with it).
LANG_CODE = re.compile(
    r"[A-Za-z]{2,3}(?:[-_](?:[A-Za-z]{4}|[A-Za-z]{2}|[0-9]{3}|[A-Za-z0-9]{5,8}|[0-9][A-Za-z0-9]{3}))*"
)


def lang_code(stem: str) -> str:
    """A file name's language code as the browser writes it: pt_BR.po is pt-BR, DE.po is de."""
    first, *rest = stem.replace("_", "-").split("-")
    return "-".join([first.lower(), *rest])


def _po_files(folder: Path) -> dict[str, Path]:
    """The .po files in a folder that are languages, by their code in lower case (which compares them; on
    Windows and macOS de.po and DE.po are one file anyway). Two for one code (pt-BR.po and pt_BR.po): the
    first by name."""
    out: dict[str, Path] = {}
    try:
        for p in sorted(folder.iterdir()):
            if p.suffix.lower() == ".po" and LANG_CODE.fullmatch(p.stem) and p.is_file():
                out.setdefault(lang_code(p.stem).lower(), p)
    except OSError:
        pass
    return out


def own_po(lang: str) -> Path | None:
    """The owner's own file for a language, in the data folder (pt_BR.po for pt-BR), if there is one."""
    return _po_files(config.TRANSLATIONS_DIR).get(lang_code(lang).lower()) if LANG_CODE.fullmatch(lang) else None


def N_(text: str) -> str:
    """Marks a text for translation where it's defined; it's translated where it's shown (with t())."""
    return text


def Nn_(singular: str, plural: str) -> tuple[str, str]:
    """N_() for a text with a plural form, e.g. a notification's title (Nn_("{n} new series", "{n} new series")):
    the pair, translated where it's shown (with tn(), or values["n"] for a notification)."""
    return singular, plural


# --- reading .po files ---------------------------------------------------------------------------


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) < 2 or s[0] != '"' or s[-1] != '"':
        raise ValueError(f"not a quoted string: {s}")
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), s[1:-1])


def parse_po(text: str) -> list[dict]:
    """The entries of a .po/.pot file: {"id", "plural", "strs" (msgstr or msgstr[i] by index), "refs",
    "ctx"}. The header is the entry with id "". Obsolete entries (#~) are left out."""
    entries, cur, key = [], None, None

    def finish() -> None:
        if cur is not None and "id" in cur:
            entries.append(cur)

    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        try:
            if not line:
                finish()
                cur, key = None, None
                continue
            if line.startswith("#"):
                if cur is not None and "id" in cur:  # a comment starts the next entry
                    finish()
                    cur, key = None, None
                cur = cur or {"refs": [], "strs": {}}
                if line.startswith("#:"):
                    cur["refs"] += line[2:].split()
                continue
            cur = cur or {"refs": [], "strs": {}}
            m = re.match(r"(msgctxt|msgid_plural|msgid|msgstr(?:\[(\d+)\])?)\s+(\".*\")$", line)
            if m:
                word, index, value = m[1], m[2], _unquote(m[3])
                if word == "msgctxt":
                    if "id" in cur:  # a new entry without a blank line between
                        finish()
                        cur = {"refs": [], "strs": {}}
                    key = ("ctx",)
                elif word == "msgid":
                    if "id" in cur:
                        finish()
                        cur = {"refs": [], "strs": {}}
                    key = ("id",)
                elif word == "msgid_plural":
                    key = ("plural",)
                else:
                    key = ("strs", int(index or 0))
                if key[0] == "strs":
                    cur["strs"][key[1]] = value
                else:
                    cur[key[0]] = value
            elif line.startswith('"') and key is not None:
                value = _unquote(line)
                if key[0] == "strs":
                    cur["strs"][key[1]] += value
                else:
                    cur[key[0]] += value
            else:
                raise ValueError(f"can't read: {line}")
        except ValueError as e:
            raise ValueError(f"line {n}: {e}") from None
    finish()
    return entries


def header_fields(entries: list[dict]) -> dict:
    head = next((e for e in entries if e["id"] == "" and "ctx" not in e), None)
    out = {}
    for line in (head["strs"].get(0, "") if head else "").splitlines():
        name, _, value = line.partition(":")
        if value:
            out[name.strip()] = value.strip()
    return out


PLURAL_RE = re.compile(r"nplurals\s*=\s*(\d+)\s*;\s*plural\s*=\s*([^;]+);?")
# what a plural expression may contain: n, numbers, C operators and brackets (checked before the browser
# makes a function of it, too)
PLURAL_CHARS = re.compile(r"^[n0-9\s?:%<>=!&|()+\-*/]+$")


def plural_parts(forms: str) -> tuple[int, str]:
    m = PLURAL_RE.search(forms or DEFAULT_PLURAL) or PLURAL_RE.search(DEFAULT_PLURAL)
    if m is None:  # never: DEFAULT_PLURAL is one
        raise ValueError("DEFAULT_PLURAL isn't a Plural-Forms line")
    expr = m[2].strip()
    if not PLURAL_CHARS.match(expr):
        raise ValueError(f"Plural-Forms: {expr!r} isn't a plural expression")
    return int(m[1]), expr


class Catalog:
    """One language's translations: msgid -> msgstr, or msgid -> [forms] for plurals."""

    def __init__(
        self, lang: str, messages: dict[str, str | list[str]] | None = None, plural: str = DEFAULT_PLURAL
    ) -> None:
        self.lang = lang
        self.messages: dict[str, str | list[str]] = dict(messages or {})
        self.nplurals, self.plural_expr = plural_parts(plural)
        self._plural = gettext_lib.c2py(self.plural_expr)

    @classmethod
    def from_po(cls, lang: str, text: str) -> "Catalog":
        entries = parse_po(text)
        messages: dict[str, str | list[str]] = {}
        for e in entries:
            if e["id"] == "" or "ctx" in e:  # the header; contexts aren't used (yet)
                continue
            if "plural" in e:
                forms = [e["strs"].get(i, "") for i in range(max(e["strs"], default=-1) + 1)]
                if forms and all(forms):
                    messages[e["id"]] = forms
            elif e["strs"].get(0):
                messages[e["id"]] = e["strs"][0]
        return cls(lang, messages, header_fields(entries).get("Plural-Forms", DEFAULT_PLURAL))

    def plural_index(self, n: float) -> int:
        """The form for n. A fraction takes the form of 2, as in English and German ("1.5 seconds") and the
        Slavic languages; gettext's rules only count whole things."""
        try:
            x = abs(float(n))
            i = int(self._plural(int(x) if x.is_integer() else 2))
        except (TypeError, ValueError):
            i = 0
        return i if 0 <= i < self.nplurals else 0

    def gettext(self, msgid: str) -> str:
        v = self.messages.get(msgid)
        return v if isinstance(v, str) else msgid

    def ngettext(self, singular: str, plural: str, n: float) -> str:
        forms = self.messages.get(singular)
        if isinstance(forms, list):
            i = self.plural_index(n)
            if i < len(forms):
                return forms[i]
        return singular if n == 1 else plural

    def to_json(self) -> dict:
        """What the browser gets (MV_I18N in the page): the language, its plural rule and its texts."""
        return {"lang": self.lang, "nplurals": self.nplurals, "plural": self.plural_expr, "messages": self.messages}


# --- the languages there are, and their catalogs ------------------------------------------------

_cache: dict[tuple, Catalog | None] = {}  # (path, mtime) -> its texts; None: the file can't be read
_ENGLISH = Catalog(SOURCE)  # no texts: every msgid is shown as it is
RECHECK_SECONDS = 1.0  # how often catalog() looks at the files again (a plugin switched on, a .po changed)
# lang -> (when the files were last looked at, what they were: paths and mtimes, the catalog made of them)
_catalogs: dict[str, tuple[float, tuple, Catalog]] = {}
# (when the files were last looked at, what they were: the language plugins' and the owner's, with their
# mtimes (either may be edited in place), languages())
_languages: tuple[float, tuple, list[str]] = (0.0, (), [])


def _stamp(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _load(lang: str, path: Path) -> Catalog | None:
    """A .po file's texts, read again only when it changed. A file that can't be read is logged once
    (until it changes) and gives None."""
    stamp = _stamp(path)
    if stamp is None:
        return None
    key = (str(path), stamp)
    if key not in _cache:
        # an older version of the file is never needed again (an owner's file saved over and over)
        for old in [k for k in _cache if k[0] == key[0]]:
            del _cache[old]
        try:
            _cache[key] = Catalog.from_po(lang, path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            import logging

            logging.getLogger("mangavibe.i18n").exception("Translations in %s could not be read", path)
            _cache[key] = None
    return _cache[key]


def languages() -> list[str]:
    """The languages there are: English, then one per file of the language plugins and in the owner's
    translations folder, by code (pt_BR.po is pt-BR; DE.po is de). A file that can't be read adds no language
    (it's logged once). The files are looked at again at most once a second."""
    global _languages
    now = time.monotonic()
    if _languages[2] and now - _languages[0] < RECHECK_SECONDS:
        return list(_languages[2])
    plugins = language_files()
    own = _po_files(config.TRANSLATIONS_DIR)
    stamp = tuple((str(p), _stamp(p)) for files in (plugins, own) for p in files.values())
    if _languages[1] != stamp or not _languages[2]:
        found: dict[str, str] = {}
        for files in (plugins, own):
            for key, p in files.items():
                if key != SOURCE and key not in found and _load(lang_code(p.stem), p) is not None:
                    found[key] = lang_code(p.stem)
        _languages = (now, stamp, [SOURCE, *sorted(found.values())])
    else:
        _languages = (now, stamp, _languages[2])
    return list(_languages[2])


def _plugin_folders() -> "Iterator[tuple[Plugin, Path]]":
    """The switched-on folder plugins and their i18n folders. Built-in plugins' texts are in messages.pot."""
    from app.plugins import manager

    for p in manager.enabled():
        path = manager.paths.get(p.id)
        if path is not None and path.name == "__init__.py" and not manager.is_builtin(p.id):
            yield p, path.parent / "i18n"


def language_files() -> dict[str, Path]:
    """The language plugins' files: the i18n/<lang>.po of each language a switched-on folder plugin names in
    `languages` (Plugin API 94), by its code in lower case. Two plugins for one language: the first one's
    counts, the other's only fills its gaps. English is the code itself, so nobody's file is that language."""
    out: dict[str, Path] = {}
    try:
        for plugin, folder in _plugin_folders():
            wanted = {lang_code(str(code)).lower() for code in plugin.languages} - {SOURCE}
            for key, po in _po_files(folder).items() if wanted else ():
                if key in wanted:
                    out.setdefault(key, po)
    except Exception:  # noqa: BLE001 - e.g. while the plugins load: English
        return {}
    return out


def plugin_po_files(lang: str) -> list[Path]:
    """The switched-on folder plugins' i18n/<lang>.po (Plugin API 27)."""
    return [po for _, folder in _plugin_folders() if (po := folder / f"{lang}.po").is_file()]


def catalog(lang: str) -> Catalog:
    """A language's texts: the owner's own (translations/<lang>.po), then its language plugin's, then the
    other plugins' for texts neither translates. A language there's no file for is English (no texts: every
    msgid is shown as it is).

    t() calls this for every text, so the result is kept: the files are looked at again at most once a
    second, and the catalog is only made again when one of them changed (or a plugin was switched on
    or off)."""
    now = time.monotonic()
    kept = _catalogs.get(lang)
    if kept is not None and now - kept[0] < RECHECK_SECONDS:
        return kept[2]
    try:
        plugin_files = plugin_po_files(lang)
    except Exception:  # noqa: BLE001 - e.g. while the plugins load: only the owner's
        plugin_files = []
    own = own_po(lang)
    main = language_files().get(lang_code(lang).lower())
    plugin_files = [p for p in plugin_files if p != main]
    files = ([own] if own else []) + ([main] if main else []) + plugin_files
    stamps = (own is not None, main is not None, *((str(p), _stamp(p)) for p in files))
    if kept is not None and kept[1] == stamps:
        _catalogs[lang] = (now, stamps, kept[2])
        return kept[2]
    cat = _make_catalog(lang, plugin_files, own, main)
    _catalogs[lang] = (now, stamps, cat)
    return cat


def forget() -> None:
    """Make the catalogs again at the next t() (plugins were loaded, or switched on or off), and look at
    the languages' folders again."""
    global _languages
    _catalogs.clear()
    _languages = (0.0, (), [])


def _make_catalog(
    lang: str, plugin_files: Iterable[Path], own_file: Path | None = None, main_file: Path | None = None
) -> Catalog:
    # a broken file (the owner's or a plugin's) is left out, and logged once by _load: the others still count
    main = _load(lang, main_file) if main_file is not None else None
    own = _load(lang, own_file) if own_file is not None else None
    extra = [c for c in (_load(lang, p) for p in plugin_files) if c is not None]
    if own is None and not extra:
        return main or (_ENGLISH if lang == SOURCE else Catalog(lang))
    rule = main or own  # the language's file's plural rule when there is one: its plural forms are made for it
    plural = f"nplurals={rule.nplurals}; plural={rule.plural_expr};" if rule else DEFAULT_PLURAL
    merged = Catalog(lang, {}, plural)
    for c in extra:
        merged.messages.update(c.messages)
    if main is not None:
        merged.messages.update(main.messages)  # the language's own words win over the other plugins'
    if own is not None:  # and the owner's over both (a plural with another number of forms can't be used)
        merged.messages.update(
            {k: v for k, v in own.messages.items() if isinstance(v, str) or len(v) == merged.nplurals}
        )
    return merged


def match_language(accept: str | None, available: list[str] | None = None) -> str:
    """The first of the browser's languages (an Accept-Language header) the app has, else English.
    "de-AT" matches "de"; quality values are respected."""
    available = available or languages()
    wanted = []
    for i, part in enumerate((accept or "").split(",")):
        code, _, params = part.strip().partition(";")
        q = 1.0
        m = re.search(r"q\s*=\s*([0-9.]+)", params)
        if m:
            try:
                q = float(m[1])
            except ValueError:
                q = 0
        if code and q > 0:
            wanted.append((-q, i, code.strip().lower()))
    lower = {a.lower().replace("_", "-"): a for a in available}  # an owner's pt_BR.po is the browser's pt-BR
    for _, _, code in sorted(wanted):
        if code in lower:
            return lower[code]
        base = code.split("-")[0]
        if base in lower:
            return lower[base]
    return SOURCE


def pick_language(setting: str | None, accept: str | None) -> str:
    """The page's language: the saved one when the app has it, else from the browser."""
    available = languages()
    if setting and setting in available:
        return setting
    return match_language(accept, available)


# --- translating --------------------------------------------------------------------------------


class Lazy:
    """A language worked out the first time it's needed (a request's: the person's setting needs the
    database, and most requests, like saving progress, never translate anything). Then kept."""

    def __init__(self, find: Callable[[], str]) -> None:
        self._find: Callable[[], str] = find
        self._lang: str | None = None

    def get(self) -> str:
        if self._lang is None:
            self._lang = self._find()
        return self._lang


def current() -> str:
    lang = _lang.get()
    return lang.get() if isinstance(lang, Lazy) else lang


@contextmanager
def using(lang: "str | Lazy") -> "Iterator[str | Lazy]":
    """Translate into this language inside (a page being drawn), or a Lazy one (a request)."""
    token = _lang.set(lang)
    try:
        yield lang
    finally:
        _lang.reset(token)


def fill(text: str, values: dict) -> str:
    """Put the values into a text's {name} placeholders; an unknown name stays as it is."""
    if not values:
        return text
    return PLACEHOLDER.sub(lambda m: str(values[m[1]]) if m[1] in values else m[0], text)


def t(msgid: str, **values: object) -> str:
    return fill(catalog(current()).gettext(msgid), values)


def tn(singular: str, plural: str, n: float, **values: object) -> str:
    return fill(catalog(current()).ngettext(singular, plural, n), {"n": n, **values})


# --- making messages.pot from the code, and updating a language plugin's .po files (python -m app.i18n) --

ROOT = Path(__file__).resolve().parent.parent
SCAN = [("app", ("*.html", "*.js", "*.py"))]
SKIP_PARTS = {"vendor", "__pycache__"}
_STR = r"""(?:"((?:[^"\\\n]|\\.)*)"|'((?:[^'\\\n]|\\.)*)')"""
# t("…") and tn("…", "…", n) in templates and scripts (th("…") for HTML), N_("…") in Python; not obj.t( or
# format(; MangaVibe.t( and MV.t( (the built-in plugins' name for it) in plugins' scripts
_START = r"(?:(?<![\w.$])|(?<=MangaVibe\.)|(?<=\bMV\.))"
CALL_T = re.compile(_START + r"(?:t|th|N_)\(\s*" + _STR)
CALL_TN = re.compile(_START + r"tn\(\s*" + _STR + r"\s*,\s*" + _STR)


def _literal(m: re.Match[str], first: int) -> str:
    s = m[first] if m[first] is not None else m[first + 1]
    return re.sub(r"\\(.)", lambda x: {"n": "\n", "t": "\t"}.get(x[1], x[1]), s)


def source_files() -> Iterator[Path]:
    for folder, patterns in SCAN:
        for pattern in patterns:
            for path in sorted((ROOT / folder).rglob(pattern)):
                if not SKIP_PARTS & set(path.parts) and path.resolve() != Path(__file__).resolve():
                    yield path


def extract() -> dict[tuple[str, str | None], list[str]]:
    """{(msgid, msgid_plural or None): [files it's in]} from the app's templates, scripts and Python."""
    found: dict[tuple, list[str]] = {}
    for path in source_files():
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT).as_posix()
        if path.suffix == ".py":
            for key in python_texts(text):
                found.setdefault(key, []).append(rel)
            continue
        for m in CALL_TN.finditer(text):
            found.setdefault((_literal(m, 1), _literal(m, 3)), []).append(rel)
        for m in CALL_T.finditer(text):
            found.setdefault((_literal(m, 1), None), []).append(rel)
    found.pop(("", None), None)
    return found


# Python is read with ast (so "a" "b" across lines is one text, and comments don't count). Besides t(), tn()
# and N_(): the messages of HTTPException (translated on their way out, app/main.py), and what a plugin
# shows in Settings -> Plugins: its name, description and permissions, and the labels of its settings,
# buttons, fields and dropdowns (translated in app/api/system.py and app/api/series.py)
PLUGIN_TEXTS = {"name", "description", "permissions", "overlay_label"}
LABELLED = {"SettingDef": ("help",), "Action": ("confirm", "options_label"), "FieldDef": (), "Choice": ()}


def python_texts(text: str) -> list[tuple[str | None, str | None]]:
    import ast

    def const(node: ast.expr) -> str | None:
        return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None

    def name_of(func: ast.expr) -> str:
        return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""

    out: list[tuple[str | None, str | None]] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn, args = name_of(node.func), node.args
            if fn in ("t", "N_") and args and const(args[0]):
                out.append((const(args[0]), None))
            elif fn in ("tn", "Nn_") and len(args) >= 2 and const(args[0]) and const(args[1]):
                out.append((const(args[0]), const(args[1])))
            elif fn == "HTTPException":
                detail = args[1] if len(args) > 1 else next((k.value for k in node.keywords if k.arg == "detail"), None)
                if detail is not None and const(detail):
                    out.append((const(detail), None))
            elif fn in LABELLED:
                if len(args) > 1 and const(args[1]):
                    out.append((const(args[1]), None))
                for k in node.keywords:
                    if k.arg in LABELLED[fn] and const(k.value):
                        out.append((const(k.value), None))
                    if k.arg == "options" and isinstance(k.value, ast.List):
                        for opt in k.value.elts:
                            if isinstance(opt, ast.Tuple) and len(opt.elts) == 2 and const(opt.elts[1]):
                                out.append((const(opt.elts[1]), None))
        elif isinstance(node, ast.ClassDef) and any(name_of(b) == "Plugin" for b in node.bases):
            for item in node.body:
                if not (
                    isinstance(item, ast.Assign)
                    and len(item.targets) == 1
                    and isinstance(item.targets[0], ast.Name)
                    and item.targets[0].id in PLUGIN_TEXTS
                ):
                    continue
                values = item.value.elts if isinstance(item.value, ast.List) else [item.value]
                out += [(const(v), None) for v in values if const(v)]
    return out


def _quote(s: str) -> str:
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t")
    if "\n" not in s:
        return f'"{s}"'
    lines = s.split("\n")
    parts = [line + "\\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    return '""\n' + "\n".join(f'"{p}"' for p in parts)


def render_po(header: dict, entries: Iterable[tuple[str, str | None, list[str], dict[int, str]]]) -> str:
    """A .po/.pot file's text. entries: [(msgid, plural or None, refs, strs {index: text})]."""
    head = "".join(f"{k}: {v}\\n" for k, v in header.items())
    out = ['msgid ""', 'msgstr ""'] + [f'"{line}\\n"' for line in head.split("\\n") if line]
    out.append("")
    for msgid, plural, refs, strs in entries:
        if refs:
            out.append("#: " + " ".join(sorted(set(refs))))
        out.append("msgid " + _quote(msgid))
        if plural is not None:
            out.append("msgid_plural " + _quote(plural))
            for i in range(len(strs) or 2):  # the language's forms (update_po); the template: two
                out.append(f"msgstr[{i}] " + _quote(strs.get(i, "")))
        else:
            out.append("msgstr " + _quote(strs.get(0, "")))
        out.append("")
    return "\n".join(out)


POT_HEADER = {
    "Project-Id-Version": "MangaVibe",
    "MIME-Version": "1.0",
    "Content-Type": "text/plain; charset=UTF-8",
    "Content-Transfer-Encoding": "8bit",
}


type Found = dict[tuple[str, str | None], list[str]]  # extract(): (msgid, plural) -> the files it's in


def make_pot(found: Found | None = None) -> str:
    found = extract() if found is None else found
    entries = [(mid, pl, refs, {}) for (mid, pl), refs in sorted(found.items(), key=lambda kv: kv[0][0].lower())]
    return render_po(POT_HEADER, entries)


def update_po(po_text: str, found: Found) -> str:
    """A language's .po for the texts the code has now: the translations kept, new texts added empty,
    texts no longer in the code left out (git has them)."""
    old = parse_po(po_text)
    header = header_fields(old)
    done = {e["id"]: e["strs"] for e in old if e["id"] and "ctx" not in e}
    return _render_translated(header or {**POT_HEADER, "Plural-Forms": DEFAULT_PLURAL}, done, found)


def _render_translated(header: dict, done: dict[str, dict[int, str]], found: Found) -> str:
    """A .po file of the texts in `found`, with the translations in `done` (msgid -> strs)."""
    nplurals, _ = plural_parts(header.get("Plural-Forms", DEFAULT_PLURAL))
    entries = []
    for (mid, pl), refs in sorted(found.items(), key=lambda kv: kv[0][0].lower()):
        strs = dict(done.get(mid, {}))
        if pl is not None:
            strs = {i: strs.get(i, "") for i in range(nplurals)}
        entries.append((mid, pl, refs, strs))
    return render_po(header, entries)


def template(lang: str | None = None) -> str:
    """A file to start or bring up to date a translation of your own (Settings → Display, #508): every text
    the app has now (messages.pot's), with the language's translations filled in, its plugin's and the owner's
    own over them, so a word can be changed where it is. No language: the blank template, messages.pot.
    What it fills in is what catalog() uses: an owner's file that can't be read is left out (catalog() logs
    it), and so is a plural of theirs with a form missing or another number of forms than the rule's."""
    pot = POT.read_text(encoding="utf-8")
    if lang is None:
        return pot
    if not LANG_CODE.fullmatch(lang):
        raise ValueError(f"not a language code: {lang}")
    lang = lang_code(lang)
    found: Found = {(e["id"], e.get("plural")): e["refs"] for e in parse_po(pot) if e["id"] and "ctx" not in e}
    header = {**POT_HEADER, "Language": lang, "Plural-Forms": DEFAULT_PLURAL}
    done: dict[str, dict[int, str]] = {}
    main_rule = None
    nplurals = None  # the rule's number of forms: the language's file's when there is one, else the owner's
    # the files there are, looked up by code: no path is made of what the request asked for
    main_file = language_files().get(lang.lower())
    for path in [main_file, own_po(lang)]:
        if path is None:
            continue
        try:
            entries = parse_po(path.read_text(encoding="utf-8"))
            fields = header_fields(entries)
            n, _ = plural_parts(fields.get("Plural-Forms", DEFAULT_PLURAL))  # not a rule: the file's left out
        except (OSError, ValueError):
            continue
        header.update(fields)
        if path == main_file:
            main_rule = fields.get("Plural-Forms")
        nplurals = nplurals or n
        for e in entries:
            if not e["id"] or "ctx" in e:
                continue
            forms = [e["strs"].get(i, "") for i in range(max(e["strs"], default=-1) + 1)]
            usable = all(forms) and len(forms) == nplurals if "plural" in e else bool(e["strs"].get(0))
            if usable:
                done[e["id"]] = e["strs"]
    header["Language"] = lang
    if main_rule:  # the language's file's rule, as catalog() uses it
        header["Plural-Forms"] = main_rule
    return _render_translated(header, done, found)


def placeholders(text: str) -> set[str]:
    return set(PLACEHOLDER.findall(text))


def main(argv: list[str] | None = None) -> int:
    """python -m app.i18n: write messages.pot from the code.
    python -m app.i18n <folder>: bring each <lang>.po in a language plugin's i18n folder up to date.
    python -m app.i18n new <lang> <folder>: start a language there (an empty <lang>.po; set its Plural-Forms)."""
    argv = sys.argv[1:] if argv is None else argv
    new = argv[1] if argv[:1] == ["new"] and len(argv) == 3 else None
    if len(argv) > 1 and new is None:
        print(main.__doc__)
        return 2
    found = extract()
    if not argv:
        POT.write_text(make_pot(found), encoding="utf-8", newline="\n")
        print(f"{POT.relative_to(ROOT)}: {len(found)} texts")
        return 0
    folder = Path(argv[-1])
    if not folder.is_dir():
        print(f"{folder} is not a folder")
        return 1
    if new is not None:
        path = folder / f"{new}.po"
        if path.exists():
            print(f"{path} is there already")
            return 1
        header = {**POT_HEADER, "Language": new, "Plural-Forms": DEFAULT_PLURAL}
        path.write_text(update_po(render_po(header, []), found), encoding="utf-8", newline="\n")
        print(f"Started {path}: check its Plural-Forms, then translate")
        return 0
    for po in sorted(folder.glob("*.po")):
        po.write_text(update_po(po.read_text(encoding="utf-8"), found), encoding="utf-8", newline="\n")
        cat = Catalog.from_po(po.stem, po.read_text(encoding="utf-8"))
        print(f"{po}: {len(cat.messages)} of {len(found)} translated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
