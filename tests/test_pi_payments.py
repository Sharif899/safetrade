"""Tests for the Pi Platform API calls in app/pi_payments.py.

These run against the real create_app_payment, not the mock in
test_escrow.py, so they live in their own file without that
file's autouse fixture.
"""

from unittest.mock import patch


def test_create_payment_uses_api_to_address() -> None:
    """Pi's authenticate does not return a wallet address, even
    with the wallet_address scope. The Platform API resolves the
    uid and returns the wallet address as to_address in the
    payment record, and the Stellar transaction must go to that
    address. So create_app_payment reads to_address from the
    create response and uses it, instead of needing the address
    from sign-in."""
    import app.pi_payments as pay

    dest = "G" + "D" * 55

    class _Reply:
        status_code = 201

        def json(self):
            return {"identifier": "pay-uid-1", "to_address": dest}

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            if url.endswith("/v2/payments"):
                assert json["payment"]["uid"] == "uid-amina"
            return _Reply()

        def get(self, url, headers=None):
            # No transaction linked yet, so the payment is
            # completed by submitting a fresh one.
            class _GetReply:
                status_code = 200

                def json(self):
                    return {"identifier": "pay-uid-1", "transaction": None}

            return _GetReply()

    seen: dict = {}

    def _submit(payment_id, to_address, amount, memo, seed, net):
        seen["to_address"] = to_address
        seen["payment_id"] = payment_id
        return "txid-1"

    with (
        patch("app.pi_payments.httpx.Client", _Client),
        patch("app.pi_payments._submit_on_chain", side_effect=_submit),
        patch("app.pi_payments.PI_API_KEY", "k"),
        patch("app.pi_payments.PI_WALLET_SEED", "S" + "A" * 55),
    ):
        # The complete step also posts; the same fake client
        # returns 201 for it too.
        pid = pay.create_app_payment(
            to_address="",
            amount=0.01,
            memo="test",
            uid="uid-amina",
            api_key="k",
            wallet_seed="S" + "A" * 55,
            network="testnet",
        )
    assert pid == "pay-uid-1"
    assert seen["to_address"] == dest
    assert seen["payment_id"] == "pay-uid-1"


def test_complete_reuses_linked_transaction() -> None:
    """Pi links a payment to the first blockchain transaction
    it sees for it, and refuses a completion with a different
    one. So when the payment already has a transaction linked,
    completing must use that transaction instead of sending
    another one, or Pi answers payment_already_linked_with_a_tx."""
    import app.pi_payments as pay

    dest = "G" + "D" * 55

    class _Reply:
        status_code = 201

        def json(self):
            return {"identifier": "pay-uid-2", "to_address": dest}

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            if url.endswith("/complete"):
                assert json["txid"] == "txid-linked"
            return _Reply()

        def get(self, url, headers=None):
            class _GetReply:
                status_code = 200

                def json(self):
                    return {
                        "identifier": "pay-uid-2",
                        "transaction": {"txid": "txid-linked"},
                    }

            return _GetReply()

    submitted: list = []

    def _submit(payment_id, to_address, amount, memo, seed, net):
        submitted.append(payment_id)
        return "txid-new"

    with (
        patch("app.pi_payments.httpx.Client", _Client),
        patch("app.pi_payments._submit_on_chain", side_effect=_submit),
        patch("app.pi_payments.PI_API_KEY", "k"),
        patch("app.pi_payments.PI_WALLET_SEED", "S" + "A" * 55),
    ):
        pid = pay.create_app_payment(
            to_address="",
            amount=0.01,
            memo="test",
            uid="uid-amina",
            api_key="k",
            wallet_seed="S" + "A" * 55,
            network="testnet",
        )
    assert pid == "pay-uid-2"
    # No fresh transaction was sent; the linked one was reused.
    assert submitted == []


def _verify_reply(payment: dict):
    class _Reply:
        status_code = 200
        def json(self):
            return payment
    class _Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, headers=None): return _Reply()
    return _Client


def _payment(**over) -> dict:
    base = {
        "identifier": "pay-1", "user_uid": "uid-buyer", "amount": 10.0,
        "to_address": "GAPP", "direction": "user_to_app",
        "status": {"developer_completed": True, "cancelled": False,
                   "user_cancelled": False},
    }
    base.update(over)
    return base


def test_verify_rejects_another_buyers_payment() -> None:
    """A completed deposit by someone else must not fund this buyer."""
    import pytest
    import app.pi_payments as pay
    with (patch("app.pi_payments.httpx.Client", _verify_reply(_payment())),
          patch("app.pi_payments.PI_API_KEY", "k")):
        with pytest.raises(ValueError, match="not made by this buyer"):
            pay.verify_user_payment("pay-1", 10.0, "GAPP",
                                    expected_user_uid="uid-attacker")
        ok = pay.verify_user_payment("pay-1", 10.0, "GAPP",
                                     expected_user_uid="uid-buyer")
        assert ok["identifier"] == "pay-1"


def test_verify_rejects_cancelled_and_app_to_user() -> None:
    import pytest
    import app.pi_payments as pay
    cancelled = _payment(status={"developer_completed": True,
                                 "cancelled": True, "user_cancelled": False})
    with (patch("app.pi_payments.httpx.Client", _verify_reply(cancelled)),
          patch("app.pi_payments.PI_API_KEY", "k")):
        with pytest.raises(ValueError, match="cancelled"):
            pay.verify_user_payment("pay-1", 10.0, "GAPP",
                                    expected_user_uid="uid-buyer")
    a2u = _payment(direction="app_to_user")
    with (patch("app.pi_payments.httpx.Client", _verify_reply(a2u)),
          patch("app.pi_payments.PI_API_KEY", "k")):
        with pytest.raises(ValueError, match="user to app"):
            pay.verify_user_payment("pay-1", 10.0, "GAPP",
                                    expected_user_uid="uid-buyer")


def test_retry_of_same_payout_does_not_pay_twice() -> None:
    """Pi reports the earlier release as the ongoing payment. When its
    memo, amount and recipient match this payout, completing it is the
    payout; no fresh payment may be created."""
    import app.pi_payments as pay
    dest = "G" + "D" * 55
    posts = []
    class _Reply:
        def __init__(self, code, body): self.status_code, self._b = code, body
        def json(self): return self._b
        @property
        def text(self): return str(self._b)
    class _Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, headers=None, json=None):
            posts.append(url)
            if url.endswith("/v2/payments"):
                return _Reply(400, {"error": "ongoing_payment_found", "payment": {
                    "identifier": "pay-stuck", "from_address": "GAPP",
                    "to_address": dest, "amount": 10.0,
                    "memo": "SafeTrade st-1", "user_uid": "uid-seller",
                    "transaction": {"txid": "tx-1"}}})
            return _Reply(201, {"identifier": "pay-stuck"})
        def get(self, url, headers=None):
            return _Reply(200, {"identifier": "pay-stuck",
                                "transaction": {"txid": "tx-1"}})
    with (patch("app.pi_payments.httpx.Client", _Client),
          patch("app.pi_payments._submit_on_chain",
                side_effect=AssertionError("must not submit a second payment"))):
        pid = pay.create_app_payment(
            to_address=dest, amount=10.0, memo="SafeTrade st-1",
            uid="uid-seller", api_key="k", wallet_seed="S" + "A" * 55,
            network="testnet")
    assert pid == "pay-stuck"
    assert posts.count(posts[0]) == 1  # create attempted once only
