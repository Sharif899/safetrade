"""Security tests for SafeTrade.

Each test is an attack a real attacker would try. All of them must
fail, except the honest happy path. Pi API calls are mocked; the
escrow rules themselves are what is under test.
"""

from __future__ import annotations

import os
import tempfile
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

_tmp = tempfile.mkdtemp()
os.environ["SAFETRADE_DATA"] = os.path.join(_tmp, "trades.json")
os.environ["SAFETRADE_AUDIT"] = os.path.join(_tmp, "audit.jsonl")
os.environ["SAFETRADE_LOCK"] = os.path.join(_tmp, "trades.lock")
os.environ["SAFETRADE_ADMIN"] = "fatimat89"

from app.main import app  # noqa: E402

client = TestClient(app)

# token -> verified Pi username
TOKENS = {
    "token-amina": "amina",
    "token-bola": "bola",
    "token-chidi": "chidi",
    "token-admin": "fatimat89",
}

# payment_id -> (amount, ok). "pay-good-<n>" is accepted for any n and
# always matches the expected amount, so each test gets a fresh id.
def _username(token: str) -> str:
    if token not in TOKENS:
        raise ValueError("invalid Pi access token")
    return TOKENS[token]


def _verify(payment_id: str, amount: float, to: str) -> dict:
    if payment_id == "pay-fake":
        raise ValueError("payment is not completed")
    if payment_id == "pay-wrong-amount":
        raise ValueError("payment amount does not match price")
    if payment_id.startswith("pay-good-"):
        return {"identifier": payment_id, "amount": amount}
    raise ValueError("payment not found")


_pay_n = [0]
_release_n = [0]


def _fresh_pay_id() -> str:
    _pay_n[0] += 1
    return f"pay-good-{_pay_n[0]}"


def _create_app(to_address: str, amount: float, memo: str, uid: str) -> str:
    _release_n[0] += 1
    return f"pay-release-{_release_n[0]}"


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _listing(price: float = 10.0, seller_token: str = "token-amina") -> dict:
    reply = client.post(
        "/api/listings",
        json={"title": "Used phone", "description": "Clean.", "price_pi": price},
        headers=_auth(seller_token),
    )
    assert reply.status_code == 201, reply.text
    return reply.json()["listing"]


def _pay(tid: str, payment_id: str | None = None, buyer_token: str = "token-bola"):
    return client.post(
        f"/api/trades/{tid}/pay",
        json={"payment_id": payment_id or _fresh_pay_id()},
        headers=_auth(buyer_token),
    )


@pytest.fixture(autouse=True)
def _mock_pi():
    import app.main as main_mod

    main_mod._RATE.clear()
    with (
        patch("app.main.pi_payments.get_username", side_effect=_username),
        patch("app.main.pi_payments.verify_user_payment", side_effect=_verify),
        patch("app.main.pi_payments.create_app_payment", side_effect=_create_app),
        patch("app.main._seller_wallet", return_value="GSELLER"),
        patch("app.main._seller_uid", return_value="uid-seller"),
        patch("app.main._buyer_wallet", return_value="GBUYER"),
        patch("app.main._buyer_uid", return_value="uid-buyer"),
    ):
        yield


def test_health() -> None:
    reply = client.get("/health")
    assert reply.status_code == 200
    assert reply.json()["service"] == "safetrade"


def test_unauthenticated_listing_rejected() -> None:
    reply = client.post(
        "/api/listings",
        json={"title": "X", "description": "", "price_pi": 5},
    )
    assert reply.status_code == 401


def test_happy_path_release_is_server_created() -> None:
    trade = _listing()
    tid = trade["id"]
    reply = _pay(tid)
    assert reply.status_code == 200
    assert reply.json()["trade"]["status"] == "paid"

    reply = client.post(f"/api/trades/{tid}/deliver", headers=_auth("token-amina"))
    assert reply.json()["trade"]["status"] == "delivered"

    reply = client.post(f"/api/trades/{tid}/confirm", headers=_auth("token-bola"))
    assert reply.status_code == 200
    final = reply.json()["trade"]
    assert final["status"] == "released"
    # The release payment was created by the server, not the client.
    assert final["release_payment_id"].startswith("pay-release-")


def test_fake_payment_id_rejected() -> None:
    trade = _listing()
    reply = _pay(trade["id"], "pay-fake")
    assert reply.status_code == 400
    assert "not completed" in reply.json()["detail"]


def test_wrong_amount_rejected() -> None:
    trade = _listing(price=10.0)
    reply = _pay(trade["id"], "pay-wrong-amount")
    assert reply.status_code == 400
    assert "does not match" in reply.json()["detail"]


def test_replayed_payment_id_rejected() -> None:
    trade = _listing()
    tid = trade["id"]
    reply = _pay(tid)
    assert reply.status_code == 200
    used_id = reply.json()["trade"]["escrow_payment_id"]
    # A second trade cannot reuse the same payment.
    trade2 = _listing()
    reply = _pay(trade2["id"], used_id)
    assert reply.status_code == 400
    assert "already used" in reply.json()["detail"]


def test_stranger_cannot_confirm() -> None:
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    client.post(f"/api/trades/{tid}/deliver", headers=_auth("token-amina"))
    # chidi is neither buyer nor seller.
    reply = client.post(f"/api/trades/{tid}/confirm", headers=_auth("token-chidi"))
    assert reply.status_code == 403


def test_seller_cannot_confirm_own_sale() -> None:
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    client.post(f"/api/trades/{tid}/deliver", headers=_auth("token-amina"))
    # The seller cannot confirm receipt to release Pi to themself.
    reply = client.post(f"/api/trades/{tid}/confirm", headers=_auth("token-amina"))
    assert reply.status_code == 403


def test_buyer_cannot_mark_delivered() -> None:
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    reply = client.post(f"/api/trades/{tid}/deliver", headers=_auth("token-bola"))
    assert reply.status_code == 400


def test_cannot_skip_states() -> None:
    trade = _listing()
    tid = trade["id"]
    reply = client.post(f"/api/trades/{tid}/deliver", headers=_auth("token-amina"))
    assert reply.status_code == 400
    reply = client.post(f"/api/trades/{tid}/confirm", headers=_auth("token-bola"))
    assert reply.status_code == 400


def test_double_confirm_rejected() -> None:
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    client.post(f"/api/trades/{tid}/deliver", headers=_auth("token-amina"))
    reply = client.post(f"/api/trades/{tid}/confirm", headers=_auth("token-bola"))
    assert reply.status_code == 200
    assert reply.json()["trade"]["status"] == "released"
    # Second confirm must fail: the trade is already released.
    reply = client.post(f"/api/trades/{tid}/confirm", headers=_auth("token-bola"))
    assert reply.status_code == 400


def test_dispute_holds_the_pi() -> None:
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    reply = client.post(
        f"/api/trades/{tid}/dispute",
        json={"reason": "Item never arrived."},
        headers=_auth("token-bola"),
    )
    assert reply.status_code == 200
    assert reply.json()["trade"]["status"] == "disputed"
    # Buyer cannot confirm a disputed trade to force a release.
    reply = client.post(f"/api/trades/{tid}/confirm", headers=_auth("token-bola"))
    assert reply.status_code == 400


def test_non_admin_cannot_resolve() -> None:
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    client.post(
        f"/api/trades/{tid}/dispute",
        json={"reason": "Wrong item."},
        headers=_auth("token-bola"),
    )
    reply = client.post(
        f"/api/trades/{tid}/resolve-refund", headers=_auth("token-bola")
    )
    assert reply.status_code == 403
    reply = client.post(
        f"/api/trades/{tid}/resolve-release", headers=_auth("token-amina")
    )
    assert reply.status_code == 403


def test_admin_resolves_refund() -> None:
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    client.post(
        f"/api/trades/{tid}/dispute",
        json={"reason": "Wrong item."},
        headers=_auth("token-bola"),
    )
    reply = client.post(
        f"/api/trades/{tid}/resolve-refund", headers=_auth("token-admin")
    )
    assert reply.status_code == 200
    assert reply.json()["trade"]["status"] == "resolved_refund"
    assert reply.json()["trade"]["refund_payment_id"].startswith("pay-release-")


def test_admin_resolves_release() -> None:
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    client.post(
        f"/api/trades/{tid}/dispute",
        json={"reason": "Late delivery."},
        headers=_auth("token-bola"),
    )
    reply = client.post(
        f"/api/trades/{tid}/resolve-release", headers=_auth("token-admin")
    )
    assert reply.status_code == 200
    assert reply.json()["trade"]["status"] == "resolved_release"


def test_no_client_release_endpoint() -> None:
    """There must be no endpoint that lets a client hand itself Pi."""
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    client.post(f"/api/trades/{tid}/deliver", headers=_auth("token-amina"))
    reply = client.post(
        f"/api/trades/{tid}/release",
        json={"payment_id": "pay-fake-release"},
        headers=_auth("token-amina"),
    )
    assert reply.status_code in (404, 405)


def test_audit_log_records_every_move() -> None:
    import json

    trade = _listing()
    tid = trade["id"]
    reply = _pay(tid)
    used_id = reply.json()["trade"]["escrow_payment_id"]
    audit_path = os.environ["SAFETRADE_AUDIT"]
    lines = [
        json.loads(line) for line in open(audit_path, encoding="utf-8") if line.strip()
    ]
    mine = [entry for entry in lines if entry["trade"] == tid]
    assert any(entry["to"] == "listed" for entry in mine)
    paid = [entry for entry in mine if entry["to"] == "paid"]
    assert len(paid) == 1
    assert paid[0]["actor"] == "bola"
    assert paid[0]["payment_id"] == used_id
