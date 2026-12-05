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
