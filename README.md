# SafeTrade

[![CI](https://github.com/Sharif899/safetrade/actions/workflows/ci.yml/badge.svg)](https://github.com/Sharif899/safetrade/actions/workflows/ci.yml)

Live: https://safetrade-eight.vercel.app

Tests: 48 passed.

Buy and sell with Pi, safely. A peer to peer Pi marketplace with escrow.

A seller lists an item with a price in Pi. A buyer pays that Pi into
escrow. SafeTrade holds it. The seller delivers. The buyer checks the
item and confirms receipt. Only then does SafeTrade release the Pi to
the seller. If anything goes wrong, either side opens a dispute and
the Pi stays held until the admin resolves it.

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

## Stack

FastAPI, Pi Auth, Pi payments (user to app for escrow, app to user
for release and refund), JSON file store with an audit log. Deployed
on Vercel.

## Licence

MIT. See LICENSE.
