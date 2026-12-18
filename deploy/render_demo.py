"""Password-protected, single-tenant Render demo."""
import os
import secrets

import uvicorn
from alembic import command
from alembic.config import Config
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response
from fastapi.security import HTTPBasic
from fastapi.staticfiles import StaticFiles


def build_demo(gateway: FastAPI) -> FastAPI:
    password = os.environ["DEMO_PASSWORD"]
    if not password.strip():
        raise ValueError("Missing demo password")
    basic = HTTPBasic(auto_error=False)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=gateway.router.lifespan_context)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if request.url.path == "/healthz":
            return Response("ok")
        credentials = await basic(request)
        if not credentials or credentials.username != "demo" or not secrets.compare_digest(
            credentials.password.encode(), password.encode()
        ):
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="RouteLLM"'})
        if request.method not in ("GET", "HEAD") and request.headers.get("origin") != (
            "https://" + request.headers.get("host", "")
        ):
            return Response(status_code=403)
        request.scope["headers"] = [
            pair for pair in request.scope["headers"] if pair[0] != b"authorization"
        ]
        return await call_next(request)

    app.mount("/api", gateway)
    app.mount("/assets", StaticFiles(directory="public/assets"))

    @app.get("/{path:path}")
    async def dashboard(path: str):
        return FileResponse("public/index.html")

    return app


if __name__ == "__main__":
    os.environ["DATABASE_URL"] = os.environ["DATABASE_URL"].replace(
        "postgresql://", "postgresql+asyncpg://", 1
    )
    command.upgrade(Config("alembic.ini"), "head")
    from routellm.gateway.main import app as gateway

    uvicorn.run(build_demo(gateway), host="0.0.0.0", port=int(os.environ["PORT"]))
