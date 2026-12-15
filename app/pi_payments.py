"""Server side Pi Platform API calls for SafeTrade.

Two rules govern this module:
1. The Pi API key and the wallet seed live only in server env vars
   (PI_NETWORK_API_KEY, PI_WALLET_SEED). They are never sent to the
   client, never logged, and never committed.
2. Nothing the client says about a payment is trusted. Every payment
   is verified against the Pi Platform API before any Pi moves or any
   trade state changes.

Endpoints used (Pi Platform API):
- GET  /v2/me                    verify a user access token -> username
- GET  /v2/payments/{id}         verify a payment: amount, parties, status
- POST /v2/payments              create an app to user payment
- POST /v2/payments/{id}/complete  mark a payment complete with its txid

The app to user payment is created and submitted by the SERVER only,
signed with the wallet seed. The client never creates a release.
"""

from __future__ import annotations

import os
from urllib.parse import quote

import httpx

PI_API_BASE = os.environ.get("PI_API_BASE", "https://api.minepi.com")
PI_API_KEY = os.environ.get("PI_NETWORK_API_KEY", "")
PI_WALLET_SEED = os.environ.get("PI_WALLET_SEED", "")
PI_APP_WALLET = os.environ.get("PI_APP_WALLET", "")
PI_NETWORK = os.environ.get("PI_NETWORK", "mainnet")
# The Testnet Platform API lives on the Testnet host, not the
# Mainnet host. The Testnet Horizon and the Testnet Platform API
# share api.testnet.minepi.com; the Mainnet pair share
# api.minepi.com. Using the Mainnet host with a Testnet key or a
# Testnet token returns 404, which is why the first Testnet
# payments and the sign-in registration both failed.
TESTNET_API_BASE = os.environ.get(
    "PI_TESTNET_API_BASE", "https://api.testnet.minepi.com"
)
MAINNET_HORIZON = "https://api.minepi.com"
TESTNET_HORIZON = "https://api.testnet.minepi.com"


def _headers() -> dict:
    return {"Authorization": f"Key {PI_API_KEY}"}


def _platform_base(network: str | None) -> str:
    return TESTNET_API_BASE if network == "testnet" else PI_API_BASE


def _horizon(network: str | None) -> str:
    return TESTNET_HORIZON if network == "testnet" else MAINNET_HORIZON


def get_me(access_token: str, network: str | None = None) -> dict:
    """Verify a Pi user access token against the Platform API and
    return their app-specific uid and username. The Platform API
    host follows the network: Testnet tokens are verified on the
    Testnet host, Mainnet tokens on the Mainnet host. Raises
    ValueError when the token is not valid."""
    if not access_token:
        raise ValueError("missing access token")
    url = f"{_platform_base(network)}/v2/me"
    with httpx.Client(timeout=15) as client:
        reply = client.get(url, headers={"Authorization": f"Bearer {access_token}"})
    if reply.status_code != 200:
        raise ValueError("invalid Pi access token")
    data = reply.json()
    uid = data.get("uid")
    username = data.get("username")
    if not uid or not username:
        raise ValueError("Pi account has no uid or username")
    return {"uid": str(uid), "username": str(username)}


def get_username(access_token: str, network: str | None = None) -> str:
    """Verify a Pi user access token and return the Pi username.
    Raises ValueError when the token is not valid."""
    return get_me(access_token, network=network)["username"]


def verify_user_payment(
    payment_id: str,
    expected_amount: float,
    expected_to: str,
    expected_user_uid: str | None = None,
) -> dict:
    """Verify a user to app payment (the escrow deposit) against the
    Pi Platform API. Returns the payment record. Raises ValueError
    when the payment is not a completed, uncancelled user_to_app
    payment of the exact amount to the app wallet, made by the
    expected payer. Binding the payer matters: without it, anyone
    who learns another buyer's unused payment identifier could
    claim that deposit as their own and take the goods."""
    if not PI_API_KEY:
        raise ValueError("Pi API key not configured")
    if not expected_to:
        raise ValueError("SafeTrade wallet not configured")
    url = f"{PI_API_BASE}/v2/payments/{quote(payment_id, safe='')}"
    with httpx.Client(timeout=15) as client:
        reply = client.get(url, headers=_headers())
    if reply.status_code != 200:
        raise ValueError("payment not found")
    payment = reply.json()
    if not isinstance(payment, dict):
        raise ValueError("payment not found")
    status = payment.get("status") or {}
    if status.get("developer_completed") is not True:
        raise ValueError("payment is not completed")
    if status.get("cancelled") or status.get("user_cancelled"):
        raise ValueError("payment was cancelled")
    if payment.get("direction") != "user_to_app":
        raise ValueError("payment is not a user to app payment")
    if expected_user_uid and str(payment.get("user_uid") or "") != str(
        expected_user_uid
    ):
        raise ValueError("payment was not made by this buyer")
    amount = float(payment.get("amount", 0))
    if abs(amount - expected_amount) > 0.0000001:
        raise ValueError(
            f"payment amount {amount} does not match price {expected_amount}"
        )
    to_address = payment.get("to_address", "")
    if expected_to and to_address != expected_to:
        raise ValueError("payment was not sent to the SafeTrade wallet")
    return payment


def create_app_payment(
    to_address: str,
    amount: float,
    memo: str,
    uid: str | None = None,
    api_key: str | None = None,
    wallet_seed: str | None = None,
    network: str | None = None,
    access_token: str | None = None,
) -> str:
    """Create an app to user payment (the escrow release or refund)
    and submit it to the Pi blockchain, signed with the server wallet
    seed. Returns the Pi payment identifier. Raises ValueError when
    the server wallet is not configured or the payment fails.

    This is the only way Pi leaves escrow, and it runs on the server.
    The Platform API host is api.minepi.com for both Testnet and
    Mainnet; the API key selects the environment. Only the Stellar
    Horizon differs by network. The optional arguments let the
    Testnet payment flow use Testnet credentials; the Mainnet
    escrow path uses the defaults and is unchanged.

    The recipient is identified by their app-specific uid when the
    server knows it (a user who signed in). Pi's authenticate does
    NOT return the wallet address, even with the wallet_address
    scope; the Platform API resolves the uid and returns the
    wallet address as to_address in the payment record, and the
    Stellar transaction goes to that address. When only a wallet
    address is known, it is passed as the recipient and the
    Platform API is asked to resolve it, which Pi rejects."""
    key = api_key if api_key is not None else PI_API_KEY
    seed = wallet_seed if wallet_seed is not None else PI_WALLET_SEED
    net = network if network is not None else PI_NETWORK
    if not key:
        raise ValueError("Pi API key not configured")
    if not seed:
        raise ValueError("Pi wallet seed not configured")
    if amount <= 0:
        raise ValueError("amount must be more than 0 Pi")
    base = PI_API_BASE
    # Step 1: create the payment on the Pi Platform API. The
    # recipient is identified by their app-specific uid, which is
    # all the server needs. Pi's authenticate does NOT hand the
    # app the wallet address, even with the wallet_address scope
    # granted; the Platform API resolves the uid to the wallet
    # address and returns it as to_address in the payment record.
    # That is the address the Stellar transaction goes to, so the
    # server never needs the wallet address from sign-in at all.
    # The Platform API host is api.minepi.com for both networks;
    # the API key selects Testnet or Mainnet. Only the Stellar
    # Horizon differs by network.
    url = f"{base}/v2/payments"
    body = {
        "payment": {
            "amount": amount,
            "memo": memo,
            "metadata": {"app": "safetrade"},
            "uid": uid if uid is not None else to_address,
        }
    }
    headers = {"Authorization": f"Key {key}"}
    # A payment can get stuck ongoing when the server created it
    # at Pi but the chain submission or the completion did not
    # finish (for example the function timed out). Pi then refuses
    # every new payment until the stuck one is completed. So if
    # creation answers ongoing_payment_found, complete that stuck
    # payment first, then create the new one. The stuck payment
    # arrives in the error itself, with its identifier, recipient,
    # amount, and the blockchain transaction already linked to
    # it, if any. Pi's separate incomplete list is a user endpoint
    # and comes back empty for an app to user server payment, so
    # the error is the reliable source. At most one retry, so a
    # genuinely broken flow cannot loop forever.
    for attempt in (1, 2):
        with httpx.Client(timeout=20) as client:
            reply = client.post(url, headers=headers, json=body)
        if reply.status_code in (200, 201):
            break
        if reply.status_code == 400 and attempt == 1:
            try:
                err = reply.json()
            except ValueError:
                err = {}
            if err.get("error") == "ongoing_payment_found":
                stuck = err.get("payment") or {}
                stuck_id = stuck.get("identifier")
                stuck_from = stuck.get("from_address")
                stuck_to = stuck.get("to_address")
                stuck_amount = stuck.get("amount")
                if stuck_id and stuck_from and stuck_to and stuck_amount:
                    stuck_tx = stuck.get("transaction") or {}
                    linked = (
                        stuck_tx.get("txid")
                        if isinstance(stuck_tx, dict)
                        else None
                    )
                    same_payout = (
                        stuck.get("memo") == memo
                        and abs(float(stuck_amount) - amount) <= 0.0000001
                        and (
                            (uid is not None
                             and str(stuck.get("user_uid") or "") == str(uid))
                            or stuck_to == to_address
                        )
                    )
                    try:
                        _complete_stuck_payment(
                            base, headers, str(stuck_id), str(stuck_from),
                            str(stuck_to), float(stuck_amount), memo,
                            seed, net, linked_txid=linked,
                        )
                        if same_payout:
                            # This stuck payment IS the payout being
                            # retried (its memo names the trade).
                            # Completing it settles the trade; creating
                            # a fresh payment would pay twice.
                            return str(stuck_id)
                    except ValueError:
                        # The stuck payment will not complete
                        # with any transaction Pi was given, so
                        # cancel it and let the new payment be
                        # created cleanly. The Pi already sent
                        # on chain stays in the recipient's
                        # wallet; the cancel only clears Pi's
                        # record so it stops blocking new
                        # payments.
                        cancel_payment_by_id(
                            str(stuck_id), key, net
                        )
                    continue
        # Include the Platform API's own error text, so a 400
        # says why it was rejected instead of just the status.
        detail = reply.text[:300].replace(key, "[key]")
        raise ValueError(
            f"could not create payment: {reply.status_code} {detail}"
        )
    record = reply.json()
    payment_id = record.get("identifier")
    if not payment_id:
        raise ValueError("Pi API did not return a payment identifier")
    dest = record.get("to_address") or to_address
    if not dest:
        raise ValueError("Pi API did not return a recipient address")
    # Step 2 and 3: submit on chain, then tell Pi it is complete.
    try:
        _complete_payment(
            base, headers, str(payment_id), dest, amount, memo, seed, net
        )
    except ValueError:
        # Ambiguous failure: the chain payment may have landed and
        # Pi may have completed it even though the reply was lost.
        # Ask Pi before raising, because the caller rolls the trade
        # back for a retry and a retry must not pay a second time.
        with httpx.Client(timeout=20) as client:
            check = client.get(
                f"{base}/v2/payments/{quote(str(payment_id), safe='')}",
                headers=headers,
            )
        record = check.json() if check.status_code == 200 else {}
        if (record.get("status") or {}).get("developer_completed") is True:
            return str(payment_id)
        raise
    return str(payment_id)


def _earliest_linked_txid(
    from_address: str, to_address: str, amount: float, net: str
) -> str | None:
    """Find the earliest blockchain transaction that paid the
    given amount from the given wallet to the given wallet, by
    reading the public ledger. Pi links a payment to the first
    transaction it sees, so the earliest one is the one a
    completion must use. Returns the transaction hash or None
    when none is found. Raises ValueError only on a ledger
    read failure."""
    horizon = (
        "https://api.testnet.minepi.com"
        if net == "testnet"
        else "https://api.mainnet.minepi.com"
    )
    url = (
        f"{horizon}/accounts/{to_address}/transactions"
        "?limit=20&order=asc"
    )
    with httpx.Client(timeout=20) as client:
        reply = client.get(url)
    if reply.status_code != 200:
        return None
    try:
        records = reply.json().get("_embedded", {}).get("records", [])
    except ValueError:
        return None
    for tx in records:
        if not tx.get("successful"):
            continue
        ops_url = tx.get("_links", {}).get("operations", {}).get("href")
        if not ops_url:
            continue
        with httpx.Client(timeout=20) as client:
            ops = client.get(ops_url)
        if ops.status_code != 200:
            continue
        try:
            op_records = ops.json().get("_embedded", {}).get("records", [])
        except ValueError:
            continue
        for op in op_records:
            if op.get("type") != "payment":
                continue
            if op.get("from") != from_address:
                continue
            if op.get("to") != to_address:
                continue
            try:
                if float(op.get("amount", "0")) == amount:
                    return tx.get("hash")
            except (TypeError, ValueError):
                continue
    return None


def _complete_stuck_payment(
    base: str,
    headers: dict,
    payment_id: str,
    from_address: str,
    to_address: str,
    amount: float,
    memo: str,
    seed: str,
    net: str,
    linked_txid: str | None = None,
) -> None:
    """Complete a payment that is stuck ongoing. When Pi already
    has a blockchain transaction linked to it, complete with
    that transaction; Pi refuses a completion with a different
    one. Pi links the earliest transaction it sees, so the
    public ledger is tried first, then Pi's own payment
    record, then the transaction in the refusal, and only
    when none of those reports one is a fresh transaction
    submitted. Each candidate is tried in turn; a refusal
    that says the payment is already linked to a different
    transaction moves on to the next candidate. Raises
    ValueError when every candidate fails."""
    candidates: list[str] = []
    if linked_txid:
        candidates.append(linked_txid)
    earliest = _earliest_linked_txid(from_address, to_address, amount, net)
    if earliest and earliest not in candidates:
        candidates.append(earliest)
    recorded = _linked_txid(base, headers, payment_id)
    if recorded and recorded not in candidates:
        candidates.append(recorded)
    if not candidates:
        candidates.append(
            _submit_on_chain(
                payment_id, to_address, amount, memo, seed, net
            )
        )
    complete_url = f"{base}/v2/payments/{payment_id}/complete"
    last_error = ""
    for txid in candidates:
        with httpx.Client(timeout=20) as client:
            done = client.post(
                complete_url, headers=headers, json={"txid": txid}
            )
        if done.status_code in (200, 201):
            return
        last_error = done.text[:300]
        try:
            err = done.json()
        except ValueError:
            err = {}
        if err.get("verification_error") != "payment_already_linked_with_a_tx":
            break
    raise ValueError(
        f"could not complete stuck payment {payment_id}: "
        f"{last_error}"
    )


def _complete_all_incomplete(
    api_key: str,
    seed: str,
    net: str,
    access_token: str | None = None,
) -> None:
    """Complete every incomplete server payment Pi reports.
    Each payment is completed with the blockchain transaction
    already linked to it when Pi reports one; otherwise a fresh
    transaction is submitted for it. Raises ValueError when a
    payment cannot be completed. Needs the Pioneer's access
    token, because Pi's incomplete list is a user endpoint."""
    base = PI_API_BASE
    headers = {"Authorization": f"Key {api_key}"}
    data = list_incomplete_payments(
        api_key=api_key, network=net, access_token=access_token
    )
    payments = data.get("incomplete_server_payments") or []
    if not payments:
        raise ValueError(
            "Pi reports an ongoing payment but lists none incomplete"
        )
    for item in payments:
        pid = str(item.get("identifier") or "")
        to_address = str(item.get("to_address") or "")
        amount = item.get("amount")
        if not pid or not to_address or amount is None:
            continue
        tx = item.get("transaction") or {}
        linked = tx.get("txid") if isinstance(tx, dict) else None
        if linked:
            complete_url = f"{base}/v2/payments/{pid}/complete"
            with httpx.Client(timeout=20) as client:
                done = client.post(
                    complete_url, headers=headers, json={"txid": linked}
                )
            if done.status_code not in (200, 201):
                detail = done.text[:300]
                raise ValueError(
                    f"could not complete stuck payment {pid}: "
                    f"{done.status_code} {detail}"
                )
        else:
            _complete_payment(
                base, headers, pid, to_address, float(amount),
                "", seed, net,
            )


def _complete_payment(
    base: str,
    headers: dict,
    payment_id: str,
    to_address: str,
    amount: float,
    memo: str,
    seed: str,
    net: str,
) -> None:
    """Submit the Stellar transaction for a payment and mark it
    complete at Pi. Raises ValueError when either step fails.
    Pi links a payment to the first blockchain transaction it
    sees for it, and refuses a completion with a different
    transaction. So before submitting, ask Pi whether this
    payment already has a transaction linked; if it does, use
    that transaction to complete instead of sending another
    one. This is what unblocks a payment that a previous
    attempt already paid on chain but never completed."""
    txid = _linked_txid(base, headers, payment_id)
    if txid is None:
        txid = _submit_on_chain(
            payment_id, to_address, amount, memo, seed, net
        )
    complete_url = f"{base}/v2/payments/{payment_id}/complete"
    with httpx.Client(timeout=20) as client:
        done = client.post(complete_url, headers=headers, json={"txid": txid})
    if done.status_code not in (200, 201):
        # Include Pi's own error text so the failure says why
        # the payment could not be completed.
        detail = done.text[:300]
        raise ValueError(
            f"could not complete payment on the Pi Platform API: "
            f"{done.status_code} {detail}"
        )


def cancel_payment_by_id(
    payment_id: str,
    api_key: str,
    network: str = "testnet",
) -> dict:
    """Cancel one Pi payment. Returns the updated payment
    record. Raises ValueError when Pi refuses the cancel."""
    base = PI_API_BASE
    headers = {"Authorization": f"Key {api_key}"}
    url = f"{base}/v2/payments/{payment_id}/cancel"
    with httpx.Client(timeout=20) as client:
        reply = client.post(url, headers=headers, json={})
    if reply.status_code not in (200, 201):
        detail = reply.text[:300]
        raise ValueError(
            f"could not cancel payment {payment_id}: "
            f"{reply.status_code} {detail}"
        )
    return reply.json()


def complete_payment_by_id(
    payment_id: str,
    txid: str,
    api_key: str,
    network: str = "testnet",
) -> dict:
    """Complete one Pi payment with the given blockchain
    transaction id. Returns the updated payment record.
    Raises ValueError when Pi refuses the completion."""
    base = PI_API_BASE
    headers = {"Authorization": f"Key {api_key}"}
    url = f"{base}/v2/payments/{payment_id}/complete"
    with httpx.Client(timeout=20) as client:
        reply = client.post(url, headers=headers, json={"txid": txid})
    if reply.status_code not in (200, 201):
        detail = reply.text[:300]
        raise ValueError(
            f"could not complete payment {payment_id}: "
            f"{reply.status_code} {detail}"
        )
    return reply.json()


def list_incomplete_payments(
    api_key: str | None = None,
    network: str = "testnet",
    access_token: str | None = None,
) -> dict:
    """Return the app's incomplete server payments from Pi.
    These are payments created but not yet completed; they
    block new payment creation until they are finished. The
    response lists each payment with its identifier, recipient,
    amount, and any blockchain transaction already linked.
    Pi's incomplete list is a USER endpoint: it requires the
    Pioneer's access token (Bearer), and refuses the server
    API key with invalid_authorization."""
    if not access_token:
        raise ValueError(
            "listing incomplete payments needs the Pioneer's "
            "access token; Pi refuses the server API key here"
        )
    base = PI_API_BASE
    headers = {"Authorization": f"Bearer {access_token}"}
    url = f"{base}/v2/payments/incomplete"
    with httpx.Client(timeout=20) as client:
        reply = client.get(url, headers=headers)
    if reply.status_code not in (200, 201):
        detail = reply.text[:300]
        raise ValueError(
            f"could not list incomplete payments: "
            f"{reply.status_code} {detail}"
        )
    return reply.json()


def _linked_txid(base: str, headers: dict, payment_id: str) -> str | None:
    """Return the blockchain transaction already linked to a
    payment, or None when the payment has no transaction yet.
    Pi records the transaction on the payment once it sees it
    on chain, under transaction.txid."""
    url = f"{base}/v2/payments/{payment_id}"
    with httpx.Client(timeout=20) as client:
        reply = client.get(url, headers=headers)
    if reply.status_code not in (200, 201):
        return None
    try:
        record = reply.json()
    except ValueError:
        return None
    tx = record.get("transaction") or {}
    return tx.get("txid") or None


def _submit_on_chain(
    payment_id: str,
    to_address: str,
    amount: float,
    memo: str,
    wallet_seed: str,
    network_name: str,
) -> str:
    """Build, sign and submit the Stellar transaction that moves the
    Pi from the app wallet to the recipient. Returns the txid.
    The Horizon calls use a short timeout and a single retry, so
    a slow or unreachable Horizon fails fast with a clear error
    instead of hanging until the serverless function times out.
    (The SDK default retries three times with a 33 second post
    timeout, which alone can exceed the function limit.)
    The Stellar transaction memo MUST be the Pi payment
    identifier. Pi verifies the on chain transaction against
    the payment by that identifier, so any other memo makes
    the completion fail with tx_memo_payment_identifier_
    mismatch. The payment identifier is 28 characters, which
    fits the Stellar text memo limit exactly. The human
    readable note from the create call lives on the payment
    record only; it is not the on chain memo."""
    try:
        from stellar_sdk import (  # type: ignore
            Asset,
            Keypair,
            Server,
            TransactionBuilder,
        )
        from stellar_sdk.client.requests_client import (  # type: ignore
            RequestsClient,
        )
    except ImportError as exc:
        raise ValueError("stellar-sdk is not installed") from exc
    horizon = (
        "https://api.mainnet.minepi.com"
        if network_name == "mainnet"
        else "https://api.testnet.minepi.com"
    )
    # Pi is a Stellar fork with its own network passphrases.
    # The stellar-sdk Network class has no Pi constants (there
    # is no Network.PI_TESTNET), so use the passphrases as plain
    # strings: "Pi Testnet" and "Pi Network".
    passphrase = "Pi Network" if network_name == "mainnet" else "Pi Testnet"
    keypair = Keypair.from_secret(wallet_seed)
    client = RequestsClient(request_timeout=10, post_timeout=15, num_retries=1)
    server = Server(horizon, client=client)
    try:
        source = server.load_account(keypair.public_key)
        tx = (
            TransactionBuilder(
                source_account=source,
                network_passphrase=passphrase,
                base_fee=100000,
            )
            .append_payment_op(
                destination=to_address,
                amount=str(amount),
                asset=Asset.native(),
            )
            .add_text_memo(payment_id[:28])
            .set_timeout(180)
            .build()
        )
        tx.sign(keypair)
        result = server.submit_transaction(tx)
    except ValueError:
        raise
    except Exception as exc:
        # The Stellar SDK raises its own errors (bad request,
        # account not found, connection failure). Turn them into
        # a ValueError so the API answers with a JSON error
        # instead of an Internal Server Error page.
        raise ValueError(f"blockchain submission failed: {exc}") from exc
    txid = result.get("hash")
    if not txid:
        raise ValueError("Pi blockchain did not accept the payment")
    return str(txid)
