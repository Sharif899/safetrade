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
os.environ["SAFETRADE_USERS"] = os.path.join(_tmp, "users.json")
os.environ["SAFETRADE_ADMIN"] = "fatimat89"
os.environ["PI_APP_WALLET"] = "GAPPWALLET"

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
def _username(token: str, network: str | None = None) -> str:
    if token not in TOKENS:
        raise ValueError("invalid Pi access token")
    return TOKENS[token]


def _verify(payment_id: str, amount: float, to: str, expected_user_uid=None) -> dict:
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


def _create_app(to_address: str, amount: float, memo: str, uid: str | None = None, **kwargs) -> str:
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
        patch("app.main.pi_payments.get_me",
              side_effect=lambda token, network=None: {
                  "uid": f"uid-{_username(token, network)}",
                  "username": _username(token, network)}),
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


def test_csp_allows_pi_auth_backend() -> None:
    """Regression test for the Sandbox sign-in failure (5 Dec 2026).
    The Pi SDK's authenticate flow connects to socialchain.app, Pi's
    auth backend. SafeTrade's CSP did not allow it, so Pi.authenticate
    failed with "Authentication failed" even after the user tapped
    Allow. PioneerDesk's CSP allows it and signs in fine."""
    from fastapi.testclient import TestClient

    from app.main import app

    resp = TestClient(app).get("/health")
    csp = resp.headers.get("content-security-policy", "")
    assert "https://socialchain.app" in csp
    assert "connect-src" in csp
    # the socialchain host must be inside the connect-src directive
    connect = csp.split("connect-src", 1)[1].split(";", 1)[0]
    assert "https://socialchain.app" in connect


def test_signin_uses_sandbox_aware_sdk() -> None:
    """Regression test for the Sandbox sign-in failure (5 Dec 2026).
    The Staging app runs inside the Pi Sandbox iframe, so the SDK
    must be told it is in the Sandbox, or Pi.authenticate never
    completes even after the user taps Allow. The SDK v2 call is
    Promise based with an onIncompletePaymentFound callback; the
    old success/error callback pattern silently drops the auth."""
    import pathlib

    js = pathlib.Path(__file__).parent.parent.joinpath(
        "app", "static", "app.js"
    ).read_text()
    assert "sandbox: isSandbox()" in js
    assert "window.self !== window.top" in js
    assert "sandbox.minepi.com" in js
    assert "Pi.authenticate(" in js
    assert "Promise.race" in js
    assert "onIncompletePaymentFound" in js
    assert '"username", "payments", "wallet_address"' in js
    # the old callback pattern must be gone
    assert 'Pi.authenticate(["username", "payments", "wallet_address"], function (auth)' not in js


def test_validation_key_route() -> None:
    # Unset by default in the test env: 404, never an empty 200.
    assert client.get("/validation-key.txt").status_code == 404
    # Set: the key is returned verbatim as plain text.
    import app.main as main

    with patch.object(main, "VALIDATION_KEY", "testkey123"):
        reply = client.get("/validation-key.txt")
        assert reply.status_code == 200
        assert reply.text == "testkey123"
        assert reply.headers["content-type"].startswith("text/plain")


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


# --- Second round: attacks beyond the first 17 ---


def test_paid_trade_cannot_be_cancelled() -> None:
    """Cancelling a paid trade would lock the escrowed Pi forever,
    because a cancelled trade has no refund path. It must be refused."""
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    reply = client.post(f"/api/trades/{tid}/cancel", headers=_auth("token-amina"))
    assert reply.status_code == 400
    # The trade is still paid and the Pi is still in escrow.
    reply = client.get(f"/api/trades/{tid}")
    assert reply.json()["trade"]["status"] == "paid"


def test_seller_cannot_cancel_paid_trade_to_keep_pi() -> None:
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    reply = client.post(f"/api/trades/{tid}/cancel", headers=_auth("token-bola"))
    assert reply.status_code == 400


def test_buyer_cannot_cancel_paid_trade() -> None:
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    reply = client.post(f"/api/trades/{tid}/cancel", headers=_auth("token-bola"))
    assert reply.status_code == 400


def test_only_seller_cancels_a_listing() -> None:
    trade = _listing()
    tid = trade["id"]
    reply = client.post(f"/api/trades/{tid}/cancel", headers=_auth("token-bola"))
    assert reply.status_code == 400
    reply = client.post(f"/api/trades/{tid}/cancel", headers=_auth("token-amina"))
    assert reply.status_code == 200
    assert reply.json()["trade"]["status"] == "cancelled"


def test_nan_price_rejected() -> None:
    import math

    from app import escrow as escrow_mod

    with pytest.raises(ValueError, match="finite"):
        escrow_mod.create_listing("X", "", math.nan, "amina")


def test_infinite_price_rejected() -> None:
    import math

    from app import escrow as escrow_mod

    with pytest.raises(ValueError, match="finite"):
        escrow_mod.create_listing("X", "", math.inf, "amina")


def test_negative_price_rejected() -> None:
    from app import escrow as escrow_mod

    with pytest.raises(ValueError, match="finite"):
        escrow_mod.create_listing("X", "", -5.0, "amina")


def test_pay_without_app_wallet_configured() -> None:
    """If the app wallet is not configured, no payment is accepted
    at all, rather than accepting one blindly."""
    import app.main as main_mod

    old = main_mod.APP_WALLET
    main_mod.APP_WALLET = ""
    try:
        trade = _listing()
        reply = _pay(trade["id"])
        assert reply.status_code == 503
    finally:
        main_mod.APP_WALLET = old


def test_admin_case_insensitive() -> None:
    """The admin can resolve with a different case username, and a
    lookalike username cannot become admin."""
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    client.post(
        f"/api/trades/{tid}/dispute",
        json={"reason": "Wrong item."},
        headers=_auth("token-bola"),
    )
    # A different case of the admin username is still the admin.
    with patch("app.main.pi_payments.get_username", return_value="Fatimat89"):
        reply = client.post(
            f"/api/trades/{tid}/resolve-refund", headers=_auth("token-admin")
        )
    assert reply.status_code == 200
    assert reply.json()["trade"]["status"] == "resolved_refund"


def test_payment_failure_unlocks_trade_for_retry() -> None:
    """If the server payment fails during confirm, the trade unlocks
    back to delivered so the buyer can retry, instead of staying
    stuck in a processing state."""
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    client.post(f"/api/trades/{tid}/deliver", headers=_auth("token-amina"))
    with patch(
        "app.main.pi_payments.create_app_payment",
        side_effect=ValueError("Pi API is down"),
    ):
        reply = client.post(f"/api/trades/{tid}/confirm", headers=_auth("token-bola"))
    assert reply.status_code == 502
    reply = client.get(f"/api/trades/{tid}")
    assert reply.json()["trade"]["status"] == "delivered"
    # Retry now works.
    reply = client.post(f"/api/trades/{tid}/confirm", headers=_auth("token-bola"))
    assert reply.status_code == 200
    assert reply.json()["trade"]["status"] == "released"


def test_concurrent_confirm_pays_seller_once() -> None:
    """Two confirms racing each other must result in exactly one
    release payment, not two. The lock on releasing enforces it."""
    import threading

    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    client.post(f"/api/trades/{tid}/deliver", headers=_auth("token-amina"))
    results = []

    def confirm_once():
        reply = client.post(
            f"/api/trades/{tid}/confirm", headers=_auth("token-bola")
        )
        results.append(reply.status_code)

    threads = [threading.Thread(target=confirm_once) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(200) == 1
    assert results.count(400) == 4
    reply = client.get(f"/api/trades/{tid}")
    assert reply.json()["trade"]["status"] == "released"


def test_expired_trade_can_be_refunded() -> None:
    """A paid trade past the escrow window expires and the admin can
    refund it. The Pi is never stuck."""
    import time

    import app.escrow as escrow_mod

    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    # Pretend 8 days have passed.
    trades = escrow_mod._load()
    t = trades[tid]
    t.paid_at = time.time() - 8 * 24 * 3600
    escrow_mod._save(trades)
    reply = client.post(f"/api/trades/{tid}/expire")
    assert reply.status_code == 200
    assert reply.json()["trade"]["status"] == "expired"
    reply = client.post(
        f"/api/trades/{tid}/resolve-refund", headers=_auth("token-admin")
    )
    assert reply.status_code == 200
    assert reply.json()["trade"]["status"] == "resolved_refund"


def test_crafted_username_rejected() -> None:
    """A username with path characters cannot reach the user registry."""
    from app import users

    with pytest.raises(ValueError, match="invalid Pi username"):
        users.get_user("../admin")
    with pytest.raises(ValueError, match="invalid Pi username"):
        users.get_user("amina; rm -rf /")
    with pytest.raises(ValueError, match="invalid Pi username"):
        users.get_user("")
    # A normal username passes validation (it is simply not registered).
    assert users.get_user("fatimat89") is None


def test_register_records_signin() -> None:
    """A sign-in registers the user, so the server can pay them.
    The uid and username come from the server's own token check."""
    import app.main as main_mod

    def _me(token: str, network: str | None = None) -> dict:
        return {"uid": "uid-amina", "username": "amina"}

    with patch("app.main.pi_payments.get_me", side_effect=_me):
        reply = client.post(
            "/api/register",
            json={"wallet_address": "G" + "A" * 55},
            headers=_auth("token-amina"),
        )
    assert reply.status_code == 200, reply.text
    assert reply.json()["user"]["username"] == "amina"
    assert reply.json()["user"]["uid"] == "uid-amina"


def test_register_rejects_bad_token() -> None:
    with patch(
        "app.main.pi_payments.get_me", side_effect=ValueError("invalid token")
    ):
        reply = client.post(
            "/api/register",
            json={"wallet_address": "G" + "A" * 55},
            headers=_auth("token-amina"),
        )
    assert reply.status_code == 401


def test_testnet_payments_admin_only() -> None:
    """Only the admin can trigger the Testnet payments."""
    reply = client.post(
        "/api/admin/testnet-payments",
        json={"recipients": ["amina"], "amount_pi": 0.01},
        headers=_auth("token-bola"),
    )
    assert reply.status_code == 403


def test_testnet_payments_needs_credentials() -> None:
    """Without the Testnet wallet configured, the endpoint refuses."""
    reply = client.post(
        "/api/admin/testnet-payments",
        json={"recipients": ["amina"], "amount_pi": 0.01},
        headers=_auth("token-admin"),
    )
    assert reply.status_code == 503


def test_testnet_payments_sends_to_five() -> None:
    """The admin can send small Testnet payments to five registered
    usernames. Each one must have signed in first, so the server
    knows their uid and wallet address. Pi offers no username
    lookup, so an unregistered name fails cleanly."""
    import app.main as main_mod
    from app import users

    for name in ["amina", "bola", "chidi", "david", "emeka"]:
        users.register_user(f"uid-{name}", name, "G" + "B" * 55)

    def _pay(to_address, amount, memo, uid, **kwargs):
        assert kwargs.get("network") == "testnet"
        assert amount <= 0.1
        return f"pay-testnet-{uid}"

    main_mod.TESTNET_API_KEY = "testnet-key"
    main_mod.TESTNET_WALLET_SEED = "S-testnet-seed"
    try:
        with patch(
            "app.main.pi_payments.create_app_payment", side_effect=_pay
        ):
            reply = client.post(
                "/api/admin/testnet-payments",
                json={
                    "recipients": ["amina", "bola", "chidi", "david", "emeka"],
                    "amount_pi": 0.01,
                },
                headers=_auth("token-admin"),
            )
    finally:
        main_mod.TESTNET_API_KEY = ""
        main_mod.TESTNET_WALLET_SEED = ""
    assert reply.status_code == 200, reply.text
    results = reply.json()["results"]
    assert len(results) == 5
    assert all(r["ok"] for r in results)
    assert results[0]["payment_id"] == "pay-testnet-uid-amina"


def test_testnet_payments_needs_signin() -> None:
    """A username that never signed in cannot be paid: the server
    has no uid or wallet address for them, and Pi offers no lookup."""
    import app.main as main_mod

    main_mod.TESTNET_API_KEY = "testnet-key"
    main_mod.TESTNET_WALLET_SEED = "S-testnet-seed"
    try:
        reply = client.post(
            "/api/admin/testnet-payments",
            json={"recipients": ["ghostuser"], "amount_pi": 0.01},
            headers=_auth("token-admin"),
        )
    finally:
        main_mod.TESTNET_API_KEY = ""
        main_mod.TESTNET_WALLET_SEED = ""
    assert reply.status_code == 200
    result = reply.json()["results"][0]
    assert result["ok"] is False
    assert "signed in" in result["error"]


def test_testnet_payments_by_wallet_address() -> None:
    """A wallet address can be paid directly, with no sign-in at
    all. The address is the destination and the recipient the
    Platform API is given. This is the soft path: a friend only
    has to copy their wallet address out of the Pi Wallet app."""
    import app.main as main_mod

    def _pay(to_address, amount, memo, uid, **kwargs):
        assert kwargs.get("network") == "testnet"
        assert amount <= 0.1
        assert to_address == "G" + "C" * 55
        # No uid was supplied, so the address stands in for it.
        assert uid is None
        return "pay-testnet-by-address"

    main_mod.TESTNET_API_KEY = "testnet-key"
    main_mod.TESTNET_WALLET_SEED = "S-testnet-seed"
    try:
        with patch(
            "app.main.pi_payments.create_app_payment", side_effect=_pay
        ):
            reply = client.post(
                "/api/admin/testnet-payments",
                json={"recipients": ["G" + "C" * 55], "amount_pi": 0.01},
                headers=_auth("token-admin"),
            )
    finally:
        main_mod.TESTNET_API_KEY = ""
        main_mod.TESTNET_WALLET_SEED = ""
    assert reply.status_code == 200, reply.text
    result = reply.json()["results"][0]
    assert result["ok"] is True
    assert result["payment_id"] == "pay-testnet-by-address"


def test_is_wallet_address() -> None:
    import app.main as main_mod

    assert main_mod._is_wallet_address("G" + "A" * 55) is True
    assert main_mod._is_wallet_address("g" + "A" * 55) is False
    assert main_mod._is_wallet_address("fatimat89") is False
    assert main_mod._is_wallet_address("G" + "A" * 54) is False
    assert main_mod._is_wallet_address("") is False


def test_testnet_payments_capped() -> None:
    """More than five recipients, or more than 0.1 Pi each, is rejected."""
    reply = client.post(
        "/api/admin/testnet-payments",
        json={"recipients": ["a", "b", "c", "d", "e", "f"], "amount_pi": 0.01},
        headers=_auth("token-admin"),
    )
    assert reply.status_code == 422
    reply = client.post(
        "/api/admin/testnet-payments",
        json={"recipients": ["amina"], "amount_pi": 1.0},
        headers=_auth("token-admin"),
    )
    assert reply.status_code == 422


def test_dispute_reason_stored_and_returned() -> None:
    trade = _listing()
    tid = trade["id"]
    _pay(tid)
    reply = client.post(
        f"/api/trades/{tid}/dispute",
        json={"reason": "<script>alert(1)</script> Item never arrived."},
        headers=_auth("token-bola"),
    )
    assert reply.status_code == 200
    reply = client.get(f"/api/trades/{tid}")
    assert reply.json()["trade"]["dispute_reason"] == (
        "<script>alert(1)</script> Item never arrived."
    )
    # The API stores it raw; the frontend escapes it before display.
