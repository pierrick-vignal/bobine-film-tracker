"""The hub: home page, shared middleware and one router per app."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import config
from . import database as db
from .films import enrichment, library, tmdb
from .films.routes import Database
from .films.routes import router as films_router
from .web import templates


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.initialise()
    db.backup()
    enrichment.start()
    tmdb.warm_up()
    yield


app = FastAPI(title=config.HUB_NAME, lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=config.PACKAGE_DIR / "static"), name="static")
app.include_router(films_router)


@app.middleware("http")
async def refuse_foreign_forms(request: Request, call_next):
    """Another website open in the browser must not be able to post here."""
    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
            return PlainTextResponse("Request refused.", status_code=403)
    return await call_next(request)


app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.exception_handler(HTTPException)
def show_error(request: Request, error: HTTPException):
    message = "This page does not exist." if error.detail == "Not Found" else error.detail
    return templates.TemplateResponse(
        request, "error.html", {"message": message}, status_code=error.status_code)


@app.get("/")
def hub(request: Request, database: Database):
    return templates.TemplateResponse(request, "hub.html", {
        "totals": library.totals(database),
        "can_stop": hasattr(app.state, "server"),
    })


@app.get("/health")
def health() -> dict:
    return {"app": config.HUB_NAME}


@app.post("/stop")
def stop(request: Request):
    """Close the server when it was started by launch.pyw."""
    if hasattr(app.state, "server"):
        app.state.server.should_exit = True
    return templates.TemplateResponse(request, "stopped.html")
