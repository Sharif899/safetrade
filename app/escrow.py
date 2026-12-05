"""SafeTrade escrow state machine, hardened.

Security model:
- Every state change names the actor (a Pi username verified server
  side from a Pi access token). The actor must be the buyer, the
  seller, or the admin for that move. A stranger cannot touch a trade.
- Every Pi payment is verified server side against the Pi Platform
  API before the state changes. A client supplied paymentId is never
  trusted on its own. The amount must match the listing price exactly.
- A paymentId can only be used once. Replaying a paymentId is
  rejected, so one payment can never release Pi twice.
- The Pi release to the seller is created by the SERVER, never by the
  client. The client only triggers confirm; the server pays. There is
  no client endpoint that can hand itself Pi.
- Disputes are resolved only by the admin (the app owner Pi username
  from env var SAFETRADE_ADMIN). Nobody else can release or refund
  a disputed trade.
- Every state change is written to an append only audit log with the
  time, the actor, the old and new state, and the paymentId.
- A paid trade expires after ESCROW_DAYS (default 7). After expiry
  the buyer can claim a refund and the seller cannot be paid.
- Writes are atomic: the trade file is written to a temp file and
  renamed, and a lock file serialises writers, so two requests cannot
  release the same trade at once.

States:
    listed -> paid -> delivered -> releasing -> released
    paid / delivered -> disputed -> resolving_release -> resolved_release
    disputed / expired -> refunding -> resolved_refund
    listed -> cancelled (seller only, no Pi involved)
    paid -> expired (after ESCROW_DAYS, then refundable)

Confirm and release are TWO locked steps, never one, so a race can
never pay the seller twice:
    delivered -> releasing (locks the trade, one winner)
    releasing -> released (only after the server payment succeeds)
    releasing -> delivered (payment failed, unlock for a retry)
The same pattern guards dispute resolution: disputed -> resolving_release
-> resolved_release, and disputed/expired -> refunding -> resolved_refund.
A paid trade can NEVER be cancelled, because cancelling a paid trade
would lock the escrowed Pi forever with no refund path.
"""

from __future__ import annotations

import fcntl
import json
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

def _data_dir() -> Path:
    """The directory for the JSON stores. On Vercel the deployment
    filesystem is read only, so the stores live under /tmp (the
    only writable directory in a serverless function). Locally they
    live under data/. An explicit SAFETRADE_DATA_DIR overrides
    both."""
    if os.environ.get("SAFETRADE_DATA_DIR"):
        return Path(os.environ["SAFETRADE_DATA_DIR"])
    if os.environ.get("VERCEL"):
        return Path("/tmp/safetrade")
    return Path("data")


_DATA_DIR = _data_dir()
DATA_PATH = Path(os.environ.get("SAFETRADE_DATA", str(_DATA_DIR / "trades.json")))
AUDIT_PATH = Path(os.environ.get("SAFETRADE_AUDIT", str(_DATA_DIR / "audit.jsonl")))
LOCK_PATH = Path(os.environ.get("SAFETRADE_LOCK", str(_DATA_DIR / "trades.lock")))
ADMIN = os.environ.get("SAFETRADE_ADMIN", "")
ESCROW_DAYS = float(os.environ.get("SAFETRADE_ESCROW_DAYS", "7"))
ESCROW_SECONDS = ESCROW_DAYS * 24 * 3600

VALID_TRANSITIONS = {
    "listed": {"paid", "cancelled"},
    "paid": {"delivered", "disputed", "expired"},
    "delivered": {"releasing", "disputed"},
    "releasing": {"released", "delivered"},
    "disputed": {"resolving_release", "refunding"},
    "resolving_release": {"resolved_release", "disputed"},
    "refunding": {"resolved_refund", "disputed", "expired"},
    "expired": {"refunding"},
    "released": set(),
    "resolved_refund": set(),
    "resolved_release": set(),
    "cancelled": set(),
}

# Who may perform each move. "buyer", "seller", "admin", "either party".
MOVE_ACTOR = {
    "paid": "buyer",
    "delivered": "seller",
    "releasing": "buyer",
    "released": "server",
    "disputed": "either",
    "resolving_release": "admin",
    "resolved_release": "server",
    "refunding": "admin",
    "resolved_refund": "server",
    "cancelled": "seller",
    "expired": "server",
}


@dataclass
class Trade:
    id: str
    title: str
    description: str
    price_pi: float
    seller: str
    buyer: str | None = None
    status: str = "listed"
    escrow_payment_id: str | None = None
    release_payment_id: str | None = None
    refund_payment_id: str | None = None
    dispute_reason: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    paid_at: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "Trade":
        return cls(**raw)


@contextmanager
def _locked():
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_PATH, "w", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _load() -> dict[str, Trade]:
    if not DATA_PATH.exists():
        return {}
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return {t["id"]: Trade.from_dict(t) for t in raw.values()}


def _save(trades: dict[str, Trade]) -> None:
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA_PATH.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({k: v.to_dict() for k, v in trades.items()}, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, DATA_PATH)


def _audit(trade_id: str, actor: str, old: str, new: str, payment_id: str | None) -> None:
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    line = {
        "time": time.time(),
        "trade": trade_id,
        "actor": actor,
        "from": old,
        "to": new,
        "payment_id": payment_id,
    }
    with open(AUDIT_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")


def _payment_used(trades: dict[str, Trade], payment_id: str) -> bool:
    for t in trades.values():
        if payment_id in (
            t.escrow_payment_id,
            t.release_payment_id,
            t.refund_payment_id,
        ):
            return True
    return False


def create_listing(title: str, description: str, price_pi: float, seller: str) -> Trade:
    if not title.strip():
        raise ValueError("title is required")
    # Reject NaN, Infinity, zero, negative, and absurd prices. A NaN
    # price would defeat every amount comparison, so it must be caught
    # here, not left to a float check that NaN silently passes.
    import math

    if not math.isfinite(price_pi) or price_pi <= 0 or price_pi > 100000000:
        raise ValueError("price must be a finite number more than 0 Pi")
    if len(title) > 120 or len(description) > 1000:
        raise ValueError("title or description too long")
    with _locked():
        trades = _load()
        trade = Trade(
            id="st-" + uuid.uuid4().hex[:10],
            title=title.strip(),
            description=description.strip(),
            price_pi=price_pi,
            seller=seller,
        )
        trades[trade.id] = trade
        _save(trades)
        _audit(trade.id, seller, "", "listed", None)
    return trade


def get_trade(trade_id: str) -> Trade | None:
    return _load().get(trade_id)


def list_trades(status: str | None = None) -> list[Trade]:
    trades = list(_load().values())
    if status:
        trades = [t for t in trades if t.status == status]
    return sorted(trades, key=lambda t: t.created_at, reverse=True)


def is_expired(trade: Trade, now: float | None = None) -> bool:
    if trade.status != "paid" or trade.paid_at is None:
        return False
    return (now or time.time()) - trade.paid_at > ESCROW_SECONDS


def check_actor(trade: Trade, actor: str, move: str) -> None:
    """Reject the move unless the actor is allowed to make it."""
    # A server rollback out of a processing state is always allowed:
    # only the server puts a trade into releasing/refunding/
    # resolving_release, and only the server rolls it back when the
    # Pi payment fails, so the trade can be retried.
    if trade.status in ("releasing", "refunding", "resolving_release") and actor == "server":
        return
    role = MOVE_ACTOR.get(move)
    if role == "server" and actor != "server":
        raise ValueError("this move is server only")
    # Admin comparison is case insensitive: Pi usernames are unique
    # without regard to case, so no one can become admin by changing case.
    if role == "admin" and actor.lower() != ADMIN.lower():
        raise ValueError("only the admin can do this")
    if role == "buyer" and move == "paid":
        # The buyer is established by this very move, so there is no
        # buyer to compare against yet. The one rule: a seller cannot
        # buy their own listing, and a listing can only be bought once.
        if trade.buyer is not None:
            raise ValueError("this listing already has a buyer")
        if actor == trade.seller:
            raise ValueError("a seller cannot buy their own listing")
        return
    if role == "buyer" and actor != trade.buyer:
        raise ValueError("only the buyer can do this")
    if role == "seller" and actor != trade.seller:
        raise ValueError("only the seller can do this")
    if role == "either" and actor not in (trade.buyer, trade.seller):
        raise ValueError("only the buyer or the seller can do this")


def move(trade_id: str, new_status: str, actor: str, **updates) -> Trade:
    """Move a trade. Enforces the state machine, the actor, and
    paymentId uniqueness. Raises ValueError on any violation."""
    with _locked():
        trades = _load()
        trade = trades.get(trade_id)
        if trade is None:
            raise ValueError("trade not found")
        allowed = VALID_TRANSITIONS.get(trade.status, set())
        if new_status not in allowed:
            raise ValueError(
                f"cannot move a {trade.status} trade to {new_status}"
            )
        check_actor(trade, actor, new_status)
        for key in ("escrow_payment_id", "release_payment_id", "refund_payment_id"):
            pid = updates.get(key)
            if pid and _payment_used(trades, pid):
                raise ValueError("payment already used")
        old = trade.status
        trade.status = new_status
        for key, value in updates.items():
            if hasattr(trade, key):
                setattr(trade, key, value)
        if new_status == "paid":
            trade.paid_at = time.time()
        trade.updated_at = time.time()
        trades[trade.id] = trade
        _save(trades)
        _audit(
            trade.id,
            actor,
            old,
            new_status,
            updates.get("escrow_payment_id")
            or updates.get("release_payment_id")
            or updates.get("refund_payment_id"),
        )
    return trade


def expire_trade(trade_id: str) -> Trade | None:
    """Mark a paid trade expired once the escrow window has passed.
    Returns None when the trade is not expirable yet."""
    with _locked():
        trades = _load()
        trade = trades.get(trade_id)
        if trade is None or not is_expired(trade):
            return None
        old = trade.status
        trade.status = "expired"
        trade.updated_at = time.time()
        trades[trade.id] = trade
        _save(trades)
        _audit(trade.id, "server", old, "expired", None)
    return trade
