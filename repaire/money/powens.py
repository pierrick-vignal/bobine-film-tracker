"""Client for Powens, the service that signs in to the banks and reads the balances.

The connection flow is described on https://docs.powens.com. The client secret is only used to
create the token: it is never saved.
"""

import re
from urllib.parse import urlencode

import httpx

from .. import config

client = httpx.Client(timeout=30, verify=config.TLS)

# What a connection is waiting for, by state. No state: it works. Any other one: it is lost.
NEEDS = {None: ""} | dict.fromkeys(
    ("SCARequired", "webauthRequired", "additionalInformationNeeded", "decoupled", "wrongpass"),
    "sign-in") | dict.fromkeys(("actionNeeded", "passwordExpired"), "bank") | dict.fromkeys(
    ("validating", "rateLimiting", "websiteUnavailable", "bug"), "wait")


class PowensError(Exception):
    """A problem to show to the user."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def saved() -> dict:
    """The domain, the client id, the user id and its token; empty before the keys are saved."""
    return config.read_settings().get("powens") or {}


def available() -> bool:
    """Online, the values are typed by hand, unless the access came with the data of the account."""
    return not config.online() or bool(saved())


def request(method: str, path: str, access: dict, **options) -> dict:
    headers = {"Authorization": f"Bearer {access['token']}"} if "token" in access else {}
    try:
        response = client.request(method, f"https://{access['domain']}.biapi.pro/2.0{path}",
                                  headers=headers, **options)
        payload = response.json() if response.content else {}
    except httpx.HTTPError:
        raise PowensError("Powens does not answer. Check that you are online.") from None
    except ValueError:
        payload = {}
    if response.status_code == 429:
        raise PowensError("Powens asks to wait a minute before the next request.", 429)
    if not response.is_success:
        raise PowensError(f"Powens refused the request (error {response.status_code}).",
                          response.status_code)
    return payload if isinstance(payload, dict) else {}


def still_there(access: dict) -> bool:
    try:
        request("GET", "/users/me", access)
    except PowensError as problem:
        if problem.status in (401, 403, 404):
            return False
        raise
    return True


def save_keys(domain: str, client_id: str, secret: str) -> None:
    """Check the keys by asking for a token, and keep the token.

    Asking creates a user at Powens. Keys typed again for the same application keep that user,
    and so the banks already connected.
    """
    domain = domain.strip().lower().removeprefix("https://").split("/")[0].removesuffix(".biapi.pro")
    client_id, secret = client_id.strip(), secret.strip()
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", domain):
        raise PowensError("The domain looks like name-sandbox.biapi.pro.")
    if not client_id or not secret:
        raise PowensError("Paste both the client ID and the client secret.")
    keys = {"client_id": client_id, "client_secret": secret}
    known = saved()
    same = (known.get("domain"), known.get("client_id")) == (domain, client_id)
    if known and not same and still_there(known):
        raise PowensError("These keys belong to another application. Delete the connections of "
                          "the current one first, or its banks would stay connected at Powens.")
    try:
        if same:
            answer = request("POST", "/auth/renew", {"domain": domain}, json=keys | {
                "grant_type": "client_credentials", "id_user": known["user"],
                "revoke_previous": True})
            token, user = answer.get("access_token"), known["user"]
        else:
            answer = request("POST", "/auth/init", {"domain": domain}, json=keys)
            # With keys it does not accept, Powens may still give a token that lasts 30 minutes.
            token = answer.get("auth_token") if answer.get("type") == "permanent" else None
            user = answer.get("id_user")
    except PowensError as problem:
        if problem.status in (None, 429):
            raise
        raise PowensError("Powens refuses these keys. Check the domain, the client ID and the "
                          f"client secret (error {problem.status}).") from None
    if not token or user is None:
        raise PowensError("Powens refuses these keys. Check the client ID and the client secret.")
    config.save_setting("powens", {
        "domain": domain, "client_id": client_id, "user": user, "token": token})


def webview(redirect_uri: str, state: str, connection: int | None = None,
            savings: bool = False) -> str:
    """Address of the Powens page where a bank is chosen, or signed in to again.

    Many banks open their current accounts only. Their savings need a second connection.
    """
    access = saved()
    code = request("GET", "/auth/token/code", access, params={"type": "singleAccess"}).get("code")
    if not code:
        raise PowensError("Powens did not open the connection page. Try again.")
    fields = {"domain": f"{access['domain']}.biapi.pro", "client_id": access["client_id"],
              "redirect_uri": redirect_uri, "code": code, "state": state}
    if connection is None:
        # Without it, Powens leaves out the savings, investment and employee savings sites.
        fields["connector_capabilities"] = "bankwealth" if savings else "bank,bankwealth"
    else:
        fields["connection_id"] = connection
    page = "connect" if connection is None else "reconnect"
    return f"https://webview.powens.com/fr/{page}?{urlencode(fields)}"


def read_account(account: dict) -> dict:
    # The documentation describes the type both as a code and as an object that holds it.
    kind, balance = account.get("type"), account.get("balance")
    read_at = account.get("last_update") or ""
    return {"id": account["id"], "read_at": read_at, "day": read_at[:10],
            "name": account.get("name") or account.get("original_name") or "Account",
            "type": (kind.get("name") if isinstance(kind, dict) else kind) or "",
            "balance": balance if isinstance(balance, int | float) else None,
            "currency": (account.get("currency") or {}).get("id") or "EUR"}


def connections() -> list[dict]:
    """The connected banks, what each one is waiting for, and its accounts."""
    access = saved()
    banks = request("GET", "/users/me/connections", access, params={"expand": "connector"})
    accounts = request("GET", "/users/me/accounts", access).get("accounts") or []
    return [{"id": bank["id"], "name": (bank.get("connector") or {}).get("name") or "Bank",
             "needs": NEEDS.get(bank.get("state"), "lost"),
             "detail": bank.get("error_message") or "",
             "day": (bank.get("last_update") or "")[:10],
             "accounts": [read_account(account) for account in accounts
                          if account.get("id_connection") == bank["id"]
                          and not account.get("deleted") and account.get("display") is not False]}
            for bank in banks.get("connections") or []]


def sync() -> bool:
    """Ask Powens to read every bank again. A bank may then ask to approve it on the phone.

    Powens refuses this for the banks that only the user can refresh: say if all were accepted.
    """
    accepted = True
    access = saved()
    banks = request("GET", "/users/me/connections", access).get("connections") or []
    for bank in banks:
        try:
            request("PUT", f"/users/me/connections/{bank['id']}", access, timeout=120)
        except PowensError as problem:
            if problem.status != 409:
                raise
            accepted = False
    return accepted


def transfers(account: int, after: str, until: str) -> float:
    """The money moved into an account, less what was taken out, after a day and until another."""
    found = request("GET", f"/users/me/accounts/{account}/transactions", saved(), params={
        "min_date": after, "max_date": until, "limit": 1000}).get("transactions") or []
    return round(sum(
        line.get("value") or 0 for line in found
        if line.get("type") == "transfer" and after < (line.get("date") or "")[:10] <= until), 2)


def holdings(account: int) -> list[dict]:
    """The shares and funds of an account, with the price they had at the last reading."""
    found = request("GET", f"/users/me/accounts/{account}/investments", saved())
    return [{"isin": line["code"], "label": line.get("label") or line["code"],
             "quantity": line["quantity"], "price": line["unitvalue"]}
            for line in found.get("investments") or []
            if line.get("code_type") == "ISIN" and line.get("quantity") and line.get("unitvalue")
            and not line.get("deleted")]


def forget() -> None:
    """Delete every connection at Powens, then its user, then the token kept here."""
    if access := saved():
        try:
            banks = request("GET", "/users/me/connections", access).get("connections") or []
            for bank in banks:
                request("DELETE", f"/users/me/connections/{bank['id']}", access)
            request("DELETE", "/users/me", access)
        except PowensError as problem:
            if problem.status in (401, 403):
                raise PowensError("Powens no longer accepts the saved access. Type the keys "
                                  "again, then delete.", problem.status) from None
            if problem.status != 404:  # not found: already deleted
                raise
    config.save_setting("powens", {})
