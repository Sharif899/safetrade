"""SafeTrade: a peer to peer Pi marketplace with escrow, hardened.

Security summary (full detail in SECURITY.md):
- Every mutating call carries a Pi access token. The server verifies
  it with the Pi Platform API and uses the verified username as the
  actor. The client never names the actor.
- The escrow deposit is verified server side against the Pi Platform
  API (exact amount, completed, paid to the SafeTrade wallet) before
  the trade moves to paid.
- The release is created by the SERVER, never by the client. When the
  buyer confirms receipt, the server pays the seller. There is no
  endpoint that lets a client hand itself Pi.
- Disputes are resolved only by the admin (SAFETRADE_ADMIN).
- A paymentId can only be used once. State changes are atomic and
  written to an append only audit log. A paid trade expires after
  the escrow window and can then only be refunded.
- Security headers on every response. No secrets in the client.
"""

from __future__ import annotations

import os
import time
from collections import defaultdict
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware

from . import escrow, pi_payments, users

_STATIC_DIR = Path(__file__).parent / "static"
ADMIN = os.environ.get("SAFETRADE_ADMIN", "")
APP_WALLET = os.environ.get("PI_APP_WALLET", "")
VALIDATION_KEY = os.environ.get("PI_VALIDATION_KEY", "")
# Testnet credentials, for the five app to user payments that unlock
# a Production wallet. These are the STAGING app's own key and wallet
# seed, set in Vercel as Secrets. They are never Mainnet credentials,
# and this endpoint refuses to run on Mainnet. The Testnet Platform
# API lives on api.testnet.minepi.com, not on the Mainnet host.
TESTNET_API_KEY = os.environ.get("PI_TESTNET_API_KEY", "")
TESTNET_WALLET_SEED = os.environ.get("PI_TESTNET_WALLET_SEED", "")

app = FastAPI(title="SafeTrade", version="0.1.0")


@app.exception_handler(Exception)
async def _json_errors(request: Request, exc: Exception):  # noqa: ANN001, ANN201
    """Return every unhandled error as JSON, never an HTML error
    page. The admin panel reads JSON; a server error page makes
    the frontend report a confusing parse failure instead of the
    real reason, which is what hid the payment failures."""
    return JSONResponse(
        status_code=500,
        content={"detail": f"{type(exc).__name__}: {exc}"},
    )

# --- rate limiting: 30 mutating calls per minute per IP ---
_RATE: dict[str, list[float]] = defaultdict(list)
_RATE_LIMIT = 30
_RATE_WINDOW = 60.0


def _rate_check(ip: str) -> None:
    now = time.time()
    calls = [t for t in _RATE[ip] if now - t < _RATE_WINDOW]
    if len(calls) >= _RATE_LIMIT:
        raise HTTPException(status_code=429, detail="too many requests, slow down")
    calls.append(now)
    _RATE[ip] = calls


def _clean_path(path: str) -> str:
    """Strip Vercel's rewrite prefix from a request path.

    Vercel invokes the function with the rewritten path (the rewrite
    destination /api/index, or that plus the original path), not the
    browser's original path. Without this the router 404s every
    route, so the prefix is stripped here, inside the app itself,
    where it runs no matter how the function entrypoint is invoked.
    Only the rewrite prefix is stripped. A bare /api is NOT stripped,
    because SafeTrade's own routes start with /api (/api/listings,
    /api/trades) and stripping it would break them.
    """
    for prefix in ("/api/index.py", "/api/index"):
        if path == prefix:
            return "/"
        if path.startswith(prefix + "/"):
            return path[len(prefix):]
    return path


class _SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):  # noqa: ANN001, ANN201
        request.scope["path"] = _clean_path(request.scope.get("path", "/"))
        request.scope["root_path"] = ""
        reply = await call_next(request)
        reply.headers["strict-transport-security"] = (
            "max-age=63072000; includeSubDomains; preload"
        )
        reply.headers["content-security-policy"] = (
            "default-src 'self'; "
            "frame-ancestors 'self' https://*.pinet.com https://*.minepi.com; "
            "connect-src 'self' https://socialchain.app https://api.minepi.com https://sdk.minepi.com; "
            "script-src 'self' https://sdk.minepi.com; "
            "style-src 'self'; img-src 'self' data:; "
            "base-uri 'self'; form-action 'self'"
        )
        reply.headers["x-content-type-options"] = "nosniff"
        reply.headers["referrer-policy"] = "strict-origin-when-cross-origin"
        return reply


app.add_middleware(_SecurityHeaders)


def _actor(authorization: str | None) -> str:
    """Verify a Pi access token and return the username. The token
    arrives as 'Bearer <token>'. A token from the Sandbox is a
    Testnet token and is verified on the Testnet host; a token
    from the Production app is verified on the Mainnet host. Try
    Mainnet first, then Testnet, so either sign-in works."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="sign in with Pi first")
    token = authorization[len("Bearer ") :].strip()
    for network in (None, "testnet"):
        try:
            return pi_payments.get_username(token, network=network)
        except ValueError:
            continue
    raise HTTPException(status_code=401, detail="invalid Pi access token")


def _verify_token(token: str) -> dict:
    """Verify a Pi access token on either host and return the
    uid and username. Tries Mainnet first, then Testnet."""
    for network in (None, "testnet"):
        try:
            return pi_payments.get_me(token, network=network)
        except ValueError:
            continue
    raise ValueError("invalid Pi access token")


class ListingIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    price_pi: float = Field(gt=0)


class PayIn(BaseModel):
    payment_id: str = Field(min_length=1, max_length=120)


class DisputeIn(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


@app.get("/validation-key.txt")
async def validation_key() -> Response:
    """Pi domain ownership check. Returns the validation key verbatim
    as plain text when it is set, or 404 when it is not. The key
    lives in the PI_VALIDATION_KEY env var and is never committed."""
    if not VALIDATION_KEY:
        raise HTTPException(status_code=404, detail="not set")
    return Response(content=VALIDATION_KEY, media_type="text/plain")


@app.get("/health")
async def health() -> dict:
    return {
        "ok": True,
        "service": "safetrade",
        "listings": len(escrow.list_trades(status="listed")),
        "trades": len(escrow.list_trades()),
    }


@app.get("/", response_class=HTMLResponse)
async def home() -> HTMLResponse:
    return HTMLResponse((_STATIC_DIR / "index.html").read_text(encoding="utf-8"))


@app.get("/privacy", response_class=HTMLResponse)
async def privacy() -> HTMLResponse:
    return HTMLResponse((_STATIC_DIR / "privacy.html").read_text(encoding="utf-8"))


@app.get("/terms", response_class=HTMLResponse)
async def terms() -> HTMLResponse:
    return HTMLResponse((_STATIC_DIR / "terms.html").read_text(encoding="utf-8"))


class RegisterIn(BaseModel):
    wallet_address: str | None = None


@app.post("/api/register")
async def api_register(
    body: RegisterIn, request: Request, authorization: str | None = Header(None)
) -> dict:
    """Record a user who just signed in. The server verifies their
    access token with the Pi Platform API, so the uid and username
    are Pi's own answer, not the client's claim. The wallet address
    comes from the SDK auth response. Without this record the server
    cannot pay the user, because Pi has no endpoint to look a user
    up by username."""
    _rate_check(request.client.host if request.client else "unknown")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="sign in with Pi first")
    token = authorization[len("Bearer ") :].strip()
    try:
        me = _verify_token(token)
        record = users.register_user(
            me["uid"], me["username"], body.wallet_address
        )
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    return {"user": record}


class TestnetPayIn(BaseModel):
    recipients: list[str] = Field(min_length=1, max_length=5)
    amount_pi: float = Field(default=0.01, gt=0, le=0.1)


@app.post("/api/admin/testnet-payments")
async def api_testnet_payments(
    body: TestnetPayIn, request: Request, authorization: str | None = Header(None)
) -> dict:
    """Admin only. Sends small Testnet app to user payments to the
    named Pi usernames or wallet addresses. Pi requires the Staging
    app to have paid 5 unique wallets before it will approve a
    Production wallet, and this is how those five payments are made.
    A username works when that person has signed in to SafeTrade
    first, so the server knows their app-specific uid and wallet
    address. A wallet address (a G... address, copied from the Pi
    Wallet app) works without any sign-in: Pi's own Wallet docs
    describe the app to user payout as specifying the recipient's
    wallet address and amount, and the funds move straight out of
    the developer wallet. Testnet Pi only, capped at 5 recipients
    and 0.1 Pi each. Nothing here touches Mainnet, and it refuses
    to run unless the Testnet credentials are set."""
    _rate_check(request.client.host if request.client else "unknown")
    admin = _actor(authorization)
    if not ADMIN or admin.lower() != ADMIN.lower():
        raise HTTPException(status_code=403, detail="only the admin can do this")
    if not TESTNET_API_KEY or not TESTNET_WALLET_SEED:
        raise HTTPException(
            status_code=503, detail="Testnet wallet not configured"
        )
    # The admin's own Pi access token. It is passed through so
    # a stuck payment can be cleared: Pi's incomplete list is
    # a user endpoint and refuses the server API key.
    access_token = authorization[7:] if authorization else None
    results: list[dict] = []
    for recipient in body.recipients:
        try:
            if _is_wallet_address(recipient):
                # A wallet address: pay it directly, no sign-in
                # needed. The address is both the destination and
                # the recipient the Platform API is given.
                payment_id = pi_payments.create_app_payment(
                    to_address=recipient,
                    amount=body.amount_pi,
                    memo="SafeTrade test",
                    uid=None,
                    api_key=TESTNET_API_KEY,
                    wallet_seed=TESTNET_WALLET_SEED,
                    network="testnet",
                    access_token=access_token,
                )
                results.append(
                    {"username": recipient, "ok": True, "payment_id": payment_id}
                )
                continue
            who = users.get_user(recipient)
            if who is None:
                raise ValueError(
                    "user has not signed in to SafeTrade yet"
                )
            # Only the uid is needed. Pi resolves it to the wallet
            # address when the payment is created; the sign-in
            # never hands the app a wallet address, so none is
            # required on file.
            payment_id = pi_payments.create_app_payment(
                to_address=who.get("wallet_address") or "",
                amount=body.amount_pi,
                memo=f"SafeTrade test {recipient}",
                uid=who["uid"],
                api_key=TESTNET_API_KEY,
                wallet_seed=TESTNET_WALLET_SEED,
                network="testnet",
                access_token=access_token,
            )
            results.append(
                {"username": recipient, "ok": True, "payment_id": payment_id}
            )
        except ValueError as exc:
            results.append({"username": recipient, "ok": False, "error": str(exc)})
    return {"results": results}


@app.get("/api/admin/incomplete-payments")
async def api_incomplete_payments(
    authorization: str | None = Header(None),
) -> dict:
    """Admin only. Lists the app's incomplete server payments
    from Pi (payments created but not completed). This is the
    diagnostic for a stuck payment: it shows each payment's
    identifier, recipient, amount, and the blockchain
    transaction already linked to it, if any."""
    admin = _actor(authorization)
    if not ADMIN or admin.lower() != ADMIN.lower():
        raise HTTPException(status_code=403, detail="only the admin can do this")
    if not TESTNET_API_KEY:
        raise HTTPException(
            status_code=503, detail="Testnet wallet not configured"
        )
    token = authorization[7:] if authorization else None
    return pi_payments.list_incomplete_payments(
        api_key=TESTNET_API_KEY, network="testnet", access_token=token
    )


class CompletePaymentIn(BaseModel):
    payment_id: str = Field(min_length=1)
    txid: str = Field(min_length=1)


@app.post("/api/admin/complete-payment")
async def api_complete_payment(
    body: CompletePaymentIn, authorization: str | None = Header(None)
) -> dict:
    """Admin only. Completes one stuck Pi payment with the given
    blockchain transaction id. Used when a payment is linked to
    a transaction Pi already saw, and the server must finish it
    with exactly that transaction instead of sending a new one."""
    admin = _actor(authorization)
    if not ADMIN or admin.lower() != ADMIN.lower():
        raise HTTPException(status_code=403, detail="only the admin can do this")
    if not TESTNET_API_KEY:
        raise HTTPException(
            status_code=503, detail="Testnet wallet not configured"
        )
    pi_payments.complete_payment_by_id(
        payment_id=body.payment_id,
        txid=body.txid,
        api_key=TESTNET_API_KEY,
        network="testnet",
    )
    return {"ok": True, "payment_id": body.payment_id}


@app.get("/api/listings")
async def api_listings() -> dict:
    return {"listings": [t.to_dict() for t in escrow.list_trades(status="listed")]}


@app.post("/api/listings", status_code=201)
async def api_create_listing(
    body: ListingIn, request: Request, authorization: str | None = Header(None)
) -> dict:
    _rate_check(request.client.host if request.client else "unknown")
    seller = _actor(authorization)
    try:
        trade = escrow.create_listing(
            title=body.title,
            description=body.description,
            price_pi=body.price_pi,
            seller=seller,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"listing": trade.to_dict()}


@app.get("/api/trades/{trade_id}")
async def api_get_trade(trade_id: str) -> dict:
    trade = escrow.get_trade(trade_id)
    if trade is None:
        raise HTTPException(status_code=404, detail="trade not found")
    return {"trade": trade.to_dict()}


@app.post("/api/trades/{trade_id}/pay")
async def api_pay(
    trade_id: str,
    body: PayIn,
    request: Request,
    authorization: str | None = Header(None),
) -> dict:
    """Buyer pays Pi into escrow. The server verifies the payment
    with the Pi Platform API before the trade moves to paid."""
    _rate_check(request.client.host if request.client else "unknown")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="sign in with Pi first")
    try:
        me = _verify_token(authorization[len("Bearer ") :].strip())
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    buyer = me["username"]
    trade = escrow.get_trade(trade_id)
    if trade is None:
        raise HTTPException(status_code=404, detail="trade not found")
    if trade.buyer is not None and trade.buyer != buyer:
        raise HTTPException(status_code=403, detail="this trade already has a buyer")
    if trade.status != "listed":
        raise HTTPException(status_code=400, detail="this listing is not open")
    # The app wallet must be configured. Without it the payment
    # verification cannot check the recipient, so no payment is
    # accepted at all rather than accepting one blindly.
    if not APP_WALLET:
        raise HTTPException(status_code=503, detail="SafeTrade wallet not configured")
    try:
        pi_payments.verify_user_payment(
            body.payment_id, trade.price_pi, APP_WALLET,
            expected_user_uid=me["uid"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        trade = escrow.move(
            trade_id, "paid", buyer, buyer=buyer, escrow_payment_id=body.payment_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"trade": trade.to_dict()}


@app.post("/api/trades/{trade_id}/deliver")
async def api_deliver(
    trade_id: str, request: Request, authorization: str | None = Header(None)
) -> dict:
    _rate_check(request.client.host if request.client else "unknown")
    seller = _actor(authorization)
    try:
        trade = escrow.move(trade_id, "delivered", seller)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"trade": trade.to_dict()}


@app.post("/api/trades/{trade_id}/confirm")
async def api_confirm(
    trade_id: str, request: Request, authorization: str | None = Header(None)
) -> dict:
    """Buyer confirms receipt. The SERVER then pays the seller.
    Two locked steps, so a race can never pay the seller twice:
    delivered -> releasing (locks the trade, one winner), then the
    server creates the payment, then releasing -> released. If the
    payment fails, the trade unlocks back to delivered for a retry.
    The client never creates the release payment."""
    _rate_check(request.client.host if request.client else "unknown")
    buyer = _actor(authorization)
    trade = escrow.get_trade(trade_id)
    if trade is None:
        raise HTTPException(status_code=404, detail="trade not found")
    if trade.status != "delivered":
        raise HTTPException(status_code=400, detail="trade is not delivered yet")
    if trade.buyer != buyer:
        raise HTTPException(status_code=403, detail="only the buyer can confirm")
    # Step 1: lock the trade. Only one confirm can win this.
    try:
        escrow.move(trade_id, "releasing", buyer)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Step 2: the server creates the release payment to the seller.
    try:
        release_id = pi_payments.create_app_payment(
            to_address=_seller_wallet(trade.seller),
            amount=trade.price_pi,
            memo=f"SafeTrade {trade.id}",
            uid=_seller_uid(trade.seller),
        )
    except ValueError as exc:
        escrow.move(trade_id, "delivered", "server")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    # Step 3: record the release.
    try:
        trade = escrow.move(
            trade_id, "released", "server", release_payment_id=release_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"trade": trade.to_dict()}


@app.post("/api/trades/{trade_id}/dispute")
async def api_dispute(
    trade_id: str,
    body: DisputeIn,
    request: Request,
    authorization: str | None = Header(None),
) -> dict:
    _rate_check(request.client.host if request.client else "unknown")
    actor = _actor(authorization)
    try:
        trade = escrow.move(
            trade_id, "disputed", actor, dispute_reason=body.reason
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"trade": trade.to_dict()}


@app.post("/api/trades/{trade_id}/resolve-refund")
async def api_resolve_refund(
    trade_id: str, request: Request, authorization: str | None = Header(None)
) -> dict:
    """Admin only. Refunds the buyer from escrow. The server pays.
    Two locked steps: disputed/expired -> refunding (locks), then the
    server creates the refund payment, then refunding -> resolved_refund.
    If the payment fails, the trade unlocks for a retry."""
    _rate_check(request.client.host if request.client else "unknown")
    admin = _actor(authorization)
    if not ADMIN or admin.lower() != ADMIN.lower():
        raise HTTPException(status_code=403, detail="only the admin can resolve")
    trade = escrow.get_trade(trade_id)
    if trade is None:
        raise HTTPException(status_code=404, detail="trade not found")
    if trade.status not in ("disputed", "expired"):
        raise HTTPException(status_code=400, detail="trade is not disputed")
    origin = trade.status
    try:
        escrow.move(trade_id, "refunding", admin)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        refund_id = pi_payments.create_app_payment(
            to_address=_buyer_wallet(trade),
            amount=trade.price_pi,
            memo=f"SafeTrade refund {trade.id}",
            uid=_buyer_uid(trade),
        )
    except ValueError as exc:
        escrow.move(trade_id, origin, "server")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    try:
        trade = escrow.move(
            trade_id, "resolved_refund", "server", refund_payment_id=refund_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"trade": trade.to_dict()}


@app.post("/api/trades/{trade_id}/resolve-release")
async def api_resolve_release(
    trade_id: str, request: Request, authorization: str | None = Header(None)
) -> dict:
    """Admin only. Releases the Pi to the seller. The server pays.
    Two locked steps: disputed -> resolving_release (locks), then the
    server creates the release payment, then resolving_release ->
    resolved_release. If the payment fails, the trade unlocks back to
    disputed for a retry."""
    _rate_check(request.client.host if request.client else "unknown")
    admin = _actor(authorization)
    if not ADMIN or admin.lower() != ADMIN.lower():
        raise HTTPException(status_code=403, detail="only the admin can resolve")
    trade = escrow.get_trade(trade_id)
    if trade is None:
        raise HTTPException(status_code=404, detail="trade not found")
    if trade.status != "disputed":
        raise HTTPException(status_code=400, detail="trade is not disputed")
    try:
        escrow.move(trade_id, "resolving_release", admin)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        release_id = pi_payments.create_app_payment(
            to_address=_seller_wallet(trade.seller),
            amount=trade.price_pi,
            memo=f"SafeTrade {trade.id}",
            uid=_seller_uid(trade.seller),
        )
    except ValueError as exc:
        escrow.move(trade_id, "disputed", "server")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    try:
        trade = escrow.move(
            trade_id, "resolved_release", "server", release_payment_id=release_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"trade": trade.to_dict()}


@app.post("/api/trades/{trade_id}/cancel")
async def api_cancel(
    trade_id: str, request: Request, authorization: str | None = Header(None)
) -> dict:
    _rate_check(request.client.host if request.client else "unknown")
    actor = _actor(authorization)
    try:
        trade = escrow.move(trade_id, "cancelled", actor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"trade": trade.to_dict()}


@app.post("/api/trades/{trade_id}/expire")
async def api_expire(trade_id: str) -> dict:
    """Mark a paid trade expired once the escrow window has passed.
    No auth needed: expiry is a fact of time, and it only moves the
    trade to expired, which can then only be refunded by the admin."""
    trade = escrow.expire_trade(trade_id)
    if trade is None:
        raise HTTPException(status_code=400, detail="trade is not expirable yet")
    return {"trade": trade.to_dict()}


def _is_wallet_address(value: str) -> bool:
    """True when the value looks like a Pi/Stellar wallet address:
    a G followed by 55 letters and digits. A Pi username never
    looks like this, so the two cannot be confused."""
    import re

    return bool(re.fullmatch(r"G[A-Z0-9]{55}", (value or "").strip()))


def _seller_wallet(username: str) -> str:
    """Wallet address for a seller, from the sign-in registry. The
    server never trusts a client supplied wallet address, and Pi
    has no username lookup, so the seller must have signed in."""
    who = users.get_user(username)
    if who is None or not who.get("wallet_address"):
        raise ValueError("seller has not signed in to SafeTrade yet")
    return str(who["wallet_address"])


def _seller_uid(username: str) -> str:
    who = users.get_user(username)
    if who is None or not who.get("uid"):
        raise ValueError("seller has not signed in to SafeTrade yet")
    return str(who["uid"])


def _buyer_wallet(trade) -> str:  # noqa: ANN001, ANN202
    if not trade.buyer:
        raise ValueError("trade has no buyer")
    return _seller_wallet(trade.buyer)


def _buyer_uid(trade) -> str:  # noqa: ANN001, ANN202
    if not trade.buyer:
        raise ValueError("trade has no buyer")
    return _seller_uid(trade.buyer)


app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")


@app.exception_handler(404)
async def not_found(request, exc):  # noqa: ANN001, ANN201
    return JSONResponse(status_code=404, content={"detail": "not found"})
