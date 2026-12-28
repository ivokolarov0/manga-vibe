"""The plugin contract's hooks (Plugin API 67): typed, positional-only, and every built-in plugin and example
overrides them so the app can call them the way it does (the arguments in order).

pyright (pyrightconfig.json, the Lint workflow) checks the types; this checks, without it, what would break
at runtime: a hook that needs an argument the app doesn't pass, or can't take one it does.
"""

import ast
import inspect
import typing
from pathlib import Path

from fastapi import APIRouter
from sqlalchemy import ColumnElement
from sqlalchemy.orm import InstrumentedAttribute, Session
from starlette.requests import Request

from app import plugins
from app.models import Book, Library, Series
from app.plugins import Plugin
from app.scanner.parser import Parsed
from app.users import User

ROOT = Path(__file__).resolve().parents[2]
FOLDERS = (ROOT / "app" / "plugins" / "builtin", ROOT / "examples" / "plugins")
# the names app/plugins/__init__.py imports only under TYPE_CHECKING, for the hooks' types
TYPES = {
    "APIRouter": APIRouter,
    "ColumnElement": ColumnElement,
    "InstrumentedAttribute": InstrumentedAttribute,
    "Session": Session,
    "Request": Request,
    "Book": Book,
    "Library": Library,
    "Series": Series,
    "Parsed": Parsed,
    "User": User,
}

HOOKS = {name: inspect.signature(fn) for name, fn in vars(Plugin).items() if callable(fn) and not name.startswith("_")}


def _arguments(sig):
    """The hook's arguments after self: how many, and how many must be given."""
    params = list(sig.parameters.values())[1:]
    return len(params), sum(p.default is inspect.Parameter.empty for p in params)


def test_every_hook_is_typed_and_positional_only():
    assert len(HOOKS) > 25  # the hooks were found
    for name, sig in HOOKS.items():
        params = list(sig.parameters.values())[1:]
        assert all(p.kind is inspect.Parameter.POSITIONAL_ONLY for p in params), (
            f"Plugin.{name}: the app passes hook arguments in order; end them with /"
        )
        assert all(p.annotation is not inspect.Parameter.empty for p in params), f"Plugin.{name}: type every argument"
        assert sig.return_annotation is not inspect.Signature.empty, f"Plugin.{name}: give its return type"
        typing.get_type_hints(getattr(Plugin, name), vars(plugins) | TYPES)  # every name in the types exists


def test_context_is_typed():
    for name, fn in vars(plugins.Context).items():
        if callable(fn) and not name.startswith("_"):
            sig = inspect.signature(fn)
            assert all(
                p.annotation is not inspect.Parameter.empty
                for p in list(sig.parameters.values())[1:]
                if p.kind not in (p.VAR_POSITIONAL,)
            ), f"Context.{name}: type every argument"
            typing.get_type_hints(fn, vars(plugins) | TYPES)


def _plugin_classes(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any(
            (isinstance(b, ast.Name) and b.id == "Plugin") or (isinstance(b, ast.Attribute) and b.attr == "Plugin")
            for b in node.bases
        ):
            yield node


def test_built_in_plugins_and_examples_take_the_hooks_arguments():
    checked, wrong = 0, []
    for folder in FOLDERS:
        for path in sorted(folder.rglob("*.py")):
            for cls in _plugin_classes(ast.parse(path.read_text(encoding="utf-8"))):
                for fn in cls.body:
                    if not isinstance(fn, ast.FunctionDef) or fn.name not in HOOKS:
                        continue
                    a = fn.args
                    given, required = _arguments(HOOKS[fn.name])
                    positional = len(a.posonlyargs) + len(a.args) - 1  # without self
                    must = positional - len(a.defaults)
                    if (
                        (positional < given and a.vararg is None)
                        or must > required
                        or any(d is None for d in a.kw_defaults)
                    ):
                        wrong.append(
                            f"{path.relative_to(ROOT)}: {cls.name}.{fn.name} takes {positional} "
                            f"({must} required), the app passes {given} ({required} always)"
                        )
                    checked += 1
    assert checked > 35  # the plugins' hooks were found
    assert not wrong, "\n".join(wrong)
