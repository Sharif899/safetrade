# SafeTrade

![SafeTrade cover](assets/cover.svg)

[![CI](https://github.com/Sharif899/safetrade/actions/workflows/ci.yml/badge.svg)](https://github.com/Sharif899/safetrade/actions/workflows/ci.yml)

**Buy and sell with Pi, safely. Escrow holds the Pi until the deal is done.**

**Live: https://safetrade-eight.vercel.app**

| Proof | Verified value |
|---|---|
| Automated tests | 48 security focused tests in the suite |
| Release path | Server only, never the client |
| Payment verification | Pi Platform API, server side, before any state change |
| Audit trail | Append only log, atomic state changes |

## Judge route

1. Open the live app above and sign in with Pi.
2. Create a listing as a seller, then buy it from a second account.
3. Watch the Pi sit in escrow until delivery is confirmed.
4. Open a dispute on a test trade and see the Pi stay held for admin resolution.
5. Read [SECURITY.md](SECURITY.md) for the full threat model, then run the test suite below.

Built for the Pi Next hackathon by Sherif Olabode.

## Why escrow

P2P Pi trades are where Pioneers get scammed: pay first and the seller
vanishes, or deliver first and the buyer never pays. Escrow removes
both risks. The Pi is held by SafeTrade until the deal is done.

## How it works

1. Sign in with Pi.
2. A seller creates a listing: title, description, price in Pi.
3. A buyer pays Pi into escrow (user to app payment, verified server
   side against the Pi Platform API).
4. The seller marks the item delivered.
5. The buyer confirms receipt. The SERVER releases the Pi to the
   seller (app to user payment). The client never creates a release.
6. If there is a problem, either side opens a dispute. The Pi stays
   held. The admin resolves it: release to the seller or refund to
   the buyer.
7. A paid trade that is not delivered within 7 days expires and can
   only be refunded.

## Security

SafeTrade holds real Pi, so it is built to be very hard to hack. The
full threat model and controls are in SECURITY.md. In short:

- Every action is authorised by a Pi access token verified server side.
- Every payment is verified against the Pi Platform API before any
  state changes. A fake or wrong amount payment is rejected.
- A paymentId can only be used once. Replays are rejected.
- The release is created by the server, never by the client.
- Disputes are resolved only by the admin.
- State changes are atomic and written to an append only audit log.
- Security headers on every response. No secrets in the client.

## Run it

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
SAFETRADE_ADMIN=<your Pi username> .venv/bin/python -m uvicorn app.main:app --port 8002
```

Environment variables:

| Variable | Purpose |
|---|---|
| SAFETRADE_ADMIN | Pi username of the dispute admin (the app owner) |
| PI_NETWORK_API_KEY | Pi Platform API key, server only, never committed |
| PI_WALLET_SEED | Seed of the SafeTrade app wallet, server only, never committed |
| PI_APP_WALLET | Public address of the SafeTrade app wallet |
| PI_NETWORK | mainnet or testnet (default mainnet) |
| SAFETRADE_ESCROW_DAYS | Days before a paid trade expires (default 7) |
| SAFETRADE_DATA | Path to the trade store (default data/trades.json) |

## Tests

```bash
.venv/bin/python -m pytest tests/ -q
```

48 tests, all security focused. Each one is an attack a real attacker
would try, and all of them must fail except the honest happy path.
The first 17 cover the obvious attacks. The next ones cover the ones
an attacker thinks of after the first 17: a paid trade cancelled to
lock the Pi, two confirms racing to pay the seller twice, a NaN price
defeating the amount check, a missing app wallet bypassing verification,
a crafted username walking the Pi API path, and a failed payment
leaving a trade stuck.


## Architecture

```mermaid
flowchart LR
  A[Buyer pays into escrow] --> B[Server verifies with Pi API]
  B --> C[Pi held by SafeTrade]
  C --> D[Seller delivers]
  D --> E[Buyer confirms receipt]
  E --> F[Server releases Pi to seller]
  C --> G[Dispute holds Pi for admin]
```

| File | Role |
|---|---|
| `app/main.py` | FastAPI app, routes, security headers |
| `app/escrow.py` | Escrow state machine and audit log |
| `app/pi_payments.py` | Pi payment verification and release |
| `app/users.py` | Pi authenticated users |
| `tests/` | 48 attack focused tests |

## Honest limits

Before real Mainnet money at scale, the trade store needs a shared database with row locking instead of a per instance file store. Dispute resolution is admin mediated by design, so response time depends on the admin. The app wallet must be verified against the connected outgoing wallet before large value moves.

## Stack

FastAPI, Pi Auth, Pi payments (user to app for escrow, app to user
for release and refund), JSON file store with an audit log. Deployed
on Vercel.

## Licence

MIT. See LICENSE.
