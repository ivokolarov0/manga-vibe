"""Routes' return annotations are types for pyright, not response models (app/api/common.py Route)."""

import sys

from fastapi import APIRouter
from fastapi.routing import APIRoute


def test_no_route_takes_its_return_annotation_as_a_response_model(client):
    # an annotated route on a router without route_class=Route would make FastAPI check and convert
    # every answer (slower; a `dict | FileResponse` route wouldn't even start). Every router of the
    # app and its built-in plugins, once the app has started (plugins loaded).
    routers = {
        id(v): v
        for name, mod in list(sys.modules.items())
        if name.startswith("app.")
        for v in vars(mod).values()
        if isinstance(v, APIRouter)
    }
    routes = [r for router in routers.values() for r in router.routes if isinstance(r, APIRoute)]
    assert len(routes) > 100
    assert [r.path for r in routes if r.response_model is not None] == []
