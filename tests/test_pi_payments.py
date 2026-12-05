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
