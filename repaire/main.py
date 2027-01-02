"""The hub: home page, shared middleware and one router per app."""

import os
import re
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import accounts, config
from . import database as db
from .database import Database
from .films import enrichment, library, tmdb
from .films.routes import router as films_router
from .money import banks, example, portfolio
from .money.routes import router as money_router
from .server import OnePiece
from .web import templates


@asynccontextmanager
async def lifespan(_: FastAPI):
    if config.online():  # the host takes the backups
        # shortcut: titles are refreshed at start only, add a daily run if the server never sleeps.
        everyone = (*accounts.everyone(), config.GUEST)
        for account_id in everyone:
            with accounts.using(account_id):
                db.initialise()
        # Before the threads: on a network disk, two first users of a database can block each other.
        example.show_to_guests()
        for account_id in everyone:
            with accounts.using(account_id):
                enrichment.start()
    else:
        db.initialise()
        db.backup()
        enrichment.start()
    banks.start()
    tmdb.warm_up()
    yield
    enrichment.stopping.set()
    banks.stopping.set()
    db.close_kept()


app = FastAPI(title=config.HUB_NAME, lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None, max_body_size=1_000_000)
app.mount("/static", StaticFiles(directory=config.PACKAGE_DIR / "static"), name="static")
app.include_router(accounts.router)
app.include_router(films_router)
app.include_router(money_router)


# They act on the computer of the server.
LOCAL_ONLY = ("/stop", config.FILMS_PATH + "/settings/key", config.FILMS_PATH + "/settings/backup")
WITHOUT_ACCOUNT = ("/login", "/join", "/health", "/static/", "/robots.txt")
GUEST_PAGES = tuple(config.FILMS_PATH + path for path in ("/explore", "/title/", "/tmdb/"))
# The invented example of Coffre, without the pages that only hold a form.
GUEST_MONEY = re.compile(config.MONEY_PATH + r"(/accounts(/\d+)?)?")
# Only for the person who runs the app. Their referral links are shown to the others, as a list.
OWNER_ONLY = re.compile(config.MONEY_PATH + r"(/todo|/referrals/[^/]+|/accounts/\d+/step)(/.*)?")


def open_to_guests(request: Request) -> bool:
    path = request.url.path
    return path.startswith(WITHOUT_ACCOUNT) or request.method != "POST" and (
        path in ("/", config.FILMS_PATH) or path.startswith(GUEST_PAGES)
        or GUEST_MONEY.fullmatch(path) is not None)


@app.middleware("http")
async def choose_account(request: Request, call_next):
    """Online, only the pages listed above open without an account, and nothing is saved."""
    if not config.online():
        return await call_next(request)
    if request.url.path.startswith(LOCAL_ONLY):
        return PlainTextResponse("This page does not exist.", status_code=404)
    account = accounts.signed_in(request.cookies.get(accounts.COOKIE))
    if account is None and not open_to_guests(request):
        if request.method == "POST":
            return PlainTextResponse("Sign in first.", status_code=401)
        in_money = request.url.path.startswith(config.MONEY_PATH)
        return RedirectResponse(f"/login?to={config.MONEY_PATH}" if in_money else "/login",
                                status_code=303)
    request.state.account = account
    with accounts.using(account["id"] if account else config.GUEST):
        if OWNER_ONLY.fullmatch(request.url.path) and not config.owner():
            return PlainTextResponse("This page does not exist.", status_code=404)
        return await call_next(request)


@app.middleware("http")
async def refuse_foreign_forms(request: Request, call_next):
    """Another website open in the browser must not be able to post here."""
    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
            return PlainTextResponse("Request refused.", status_code=403)
    return await call_next(request)


ONLINE_HEADERS = {
    "Content-Security-Policy":
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; "
        "img-src 'self' data: https://image.tmdb.org; connect-src 'self'; base-uri 'none'; "
        "form-action 'self' https://webview.powens.com; frame-ancestors 'none'",
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",  # an invitation link is a secret
    "Permissions-Policy": "camera=(), geolocation=(), microphone=(), payment=()",
}


@app.middleware("http")
async def add_headers(request: Request, call_next):
    """What the browser may keep, and what a page may load."""
    response = await call_next(request)
    headers = response.headers
    if config.online():
        headers.update(ONLINE_HEADERS)
    if request.url.path.startswith("/static/") and response.status_code < 400:
        # The addresses change with the files, except those of the fonts, which never change.
        lasting = "v" in request.query_params or "/fonts/" in request.url.path
        headers["Cache-Control"] = ("public, max-age=31536000, immutable" if lasting
                                    else "public, max-age=86400")
    elif headers.get("content-type", "").startswith("text/html"):
        # app.js asks for a page when its link is pointed at: kept just long enough for the click.
        ahead = request.headers.get("sec-purpose", "").startswith("prefetch")
        headers["Cache-Control"] = "private, max-age=10" if ahead else "private, no-cache"
        headers.add_vary_header("Cookie")
    if request.method == "POST":  # with Vary, no page asked for before a change is shown after it
        response.set_cookie("saved", secrets.token_hex(4), samesite="lax", httponly=True,
                            secure=config.online())
    return response


app.add_middleware(OnePiece)
app.add_middleware(GZipMiddleware, compresslevel=5)  # pages are ten times lighter
app.add_middleware(TrustedHostMiddleware, allowed_hosts=[
    "127.0.0.1", "localhost", *filter(None, [os.environ.get("REPAIRE_HOST")])])


@app.exception_handler(HTTPException)
def show_error(request: Request, error: HTTPException):
    message = "This page does not exist." if error.detail == "Not Found" else error.detail
    return templates.TemplateResponse(
        request, "error.html", status_code=error.status_code, context={
            "message": message, "in_money": request.url.path.startswith(config.MONEY_PATH)})


@app.get("/")
def hub(request: Request, database: Database):
    return templates.TemplateResponse(request, "hub.html", {
        "totals": library.totals(database),
        "money": portfolio.totals(portfolio.accounts(database)),
        "can_stop": hasattr(app.state, "server"),
    })


@app.get("/robots.txt")
def robots() -> PlainTextResponse:
    """Search engines would open every title, and ask TMDB for each."""
    return PlainTextResponse("User-agent: *\nDisallow: /\n")


@app.get("/health")
def health() -> dict:
    return {"app": config.HUB_NAME}


@app.post("/stop")
def stop(request: Request):
    """Close the server when it was started by launch.pyw."""
    if hasattr(app.state, "server"):
        app.state.server.should_exit = True
    return templates.TemplateResponse(request, "stopped.html")
