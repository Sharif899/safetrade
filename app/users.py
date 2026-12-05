"""Registry of Pi users who signed in to SafeTrade.

Pi's Platform API has no endpoint to look a user up by username.
The only way to learn a user's app-specific uid and wallet address
is when they authenticate with the app: the Pi SDK returns
user.uid, user.username and user.wallet_address (with the
wallet_address scope). So every sign-in registers the user here,
and the server pays sellers, refunds buyers, and sends the five
Testnet payments from this registry, never from a username lookup
that Pi does not offer.

The registry is a JSON file, written atomically under the same lock
pattern as the trades store. A username is stored once; a later
sign-in refreshes the wallet address.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
from contextlib import contextmanager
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
USERS_PATH = Path(os.environ.get("SAFETRADE_USERS", str(_DATA_DIR / "users.json")))
LOCK_PATH = Path(os.environ.get("SAFETRADE_LOCK", str(_DATA_DIR / "trades.lock")))

_USERNAME_RE = re.compile(r"[A-Za-z0-9_]{1,60}")
_WALLET_RE = re.compile(r"G[A-Z0-9]{55}")


@contextmanager
def _locked():
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_PATH, "w", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _load() -> dict[str, dict]:
    if not USERS_PATH.exists():
        return {}
    return json.loads(USERS_PATH.read_text(encoding="utf-8"))


def _save(users: dict[str, dict]) -> None:
    USERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = USERS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(users, indent=2), encoding="utf-8")
    os.replace(tmp, USERS_PATH)


def register_user(uid: str, username: str, wallet_address: str | None) -> dict:
    """Record a user who just signed in. The uid and username come
    from the server's own verification of their access token, so the
    client cannot register someone else. The wallet address comes
    from the SDK auth response; it is stored as given and only ever
    used as a payment destination."""
    if not uid or not isinstance(uid, str) or len(uid) > 120:
        raise ValueError("invalid uid")
    if not _USERNAME_RE.fullmatch(username or ""):
        raise ValueError("invalid Pi username")
    if wallet_address and not _WALLET_RE.fullmatch(wallet_address):
        raise ValueError("invalid wallet address")
    with _locked():
        users = _load()
        record = {
            "uid": uid,
            "username": username,
            "wallet_address": wallet_address or "",
        }
        users[username.lower()] = record
        _save(users)
    return record


def get_user(username: str) -> dict | None:
    """Return the registered record for a username, or None when
    that user has never signed in to SafeTrade."""
    if not _USERNAME_RE.fullmatch(username or ""):
        raise ValueError("invalid Pi username")
    return _load().get(username.lower())


def list_users() -> list[dict]:
    return sorted(_load().values(), key=lambda u: u["username"].lower())
