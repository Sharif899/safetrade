# SafeTrade

![SafeTrade cover](assets/cover.svg)

[![CI](https://github.com/Sharif899/safetrade/actions/workflows/ci.yml/badge.svg)](https://github.com/Sharif899/safetrade/actions/workflows/ci.yml)
[![Licence MIT](https://img.shields.io/badge/licence-MIT-green.svg)](LICENSE)

**Buy and sell with Pi, safely. Escrow holds the Pi until the deal is done.**

SafeTrade is a peer to peer Pi marketplace where the Pi for a trade sits in escrow, held by the server, and is released to the seller only after the buyer confirms receipt. If anything goes wrong, either side opens a dispute and the Pi stays held until the admin resolves it. Built for the Pi Next hackathon by Sherif Olabode.

## Try It In One Minute

1. Open the live app: https://safetrade-eight.vercel.app
2. Browse the open listings. Browsing works without signing in.
3. Sign in with Pi to list an item, buy, or follow your trades.
4. Read the five step escrow explanation on the home page, then list a small item as a seller or open a listing as a buyer.
5. SafeTrade never asks for your 24 word passphrase. Never share it with anyone.

## Proof

| Proof | Verified value |
|---|---|
| Live app | https://safetrade-eight.vercel.app, answering with the sign in, escrow explanation, listings and trade lookup sections |
| Automated tests | 48 passed, rerun locally with `.venv/bin/python -m pytest tests/ -q` |
| Test split | 43 tests in `tests/test_escrow.py` and 5 tests in `tests/test_pi_payments.py` |
| Release path | Created by the server only. There is no client endpoint that creates a release |
| Payment verification | Pi Platform API, server side, exact amount and payer checked before any state change |
| Replay defence | A payment identifier can be used once across all trades and all three payment fields |
| Race defence | Confirm, refund and dispute release each lock the trade in a processing state before the server pays |
| Audit trail | Append only log recording time, trade, actor, old state, new state and payment identifier |
| Continuous integration | GitHub Actions workflow `.github/workflows/ci.yml` runs the suite on Python 3.12 |

## Contents

- [Problem](#problem)
- [Solution](#solution)
- [Features](#features)
- [How It Works](#how-it-works)
- [Architecture](#architecture)
- [Data Flow](#data-flow)
- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [Setup](#setup)
- [Environment Variables](#environment-variables)
- [API Examples](#api-examples)
- [Security](#security)
- [Testing](#testing)
- [Judge Route](#judge-route)
- [Roadmap](#roadmap)
- [Limits](#limits)
- [Contributing](#contributing)
- [Licence](#licence)

## Problem

Peer to peer Pi trades are where Pioneers get scammed. Pay first and the seller vanishes. Deliver first and the buyer never pays. A chat screenshot proves nothing, and there is no neutral party holding the Pi while the goods change hands.

The obvious fix, a middleman who holds the Pi, creates a second problem. The middleman becomes the target. If a client can trigger a release, replay a payment, race two confirmations, or resolve its own dispute, the escrow is worse than no escrow because both sides trusted it.

So SafeTrade has to solve two problems at once: remove the trust problem between buyer and seller, and make the escrow itself very hard to rob.

## Solution

SafeTrade holds the Pi in the app wallet between payment and confirmed delivery, and every movement of that Pi is decided by the server.

1. A seller lists an item with a title, a description and a price in Pi.
2. A buyer pays that exact amount into escrow as a user to app Pi payment.
3. The server verifies the payment against the Pi Platform API before the trade is marked paid. Amount, direction, completion, cancellation state, recipient wallet and payer identity are all checked.
4. The seller marks the item delivered.
5. The buyer confirms receipt. Only then does the server create the app to user payment that releases the Pi to the seller.
6. If there is a problem, either party opens a dispute. The Pi stays held. Only the admin can release it to the seller or refund it to the buyer.
7. A paid trade that is not delivered inside the escrow window, 7 days by default, expires and can then only be refunded.

The client never creates a release, never names the actor, and never supplies a wallet address that the server trusts. The actor on every mutating call is the Pi username the Platform API returns for the access token.

## Features

### Marketplace

- Open listings are public. `GET /api/listings` returns every trade still in the listed state, newest first.
- Listing creation needs Pi sign in. Title is capped at 120 characters and description at 1000 characters.
- Prices must be finite, greater than zero and at most 100,000,000 Pi. NaN, infinity, zero and negative prices are rejected before they can defeat an amount comparison.
- A seller cannot buy their own listing, and a listing can only be bought once.
- Only the seller can cancel, and only a listing with no Pi in it. A paid trade can never be cancelled, because cancelling it would lock the escrowed Pi forever with no refund path.
- A trade can be followed by its identifier through `GET /api/trades/{trade_id}` and the follow a trade section on the home page.
- Privacy and terms pages are served at `/privacy` and `/terms`.

### Escrow Lifecycle

- Twelve states: listed, paid, delivered, releasing, released, disputed, resolving release, resolved release, refunding, resolved refund, expired and cancelled. In code the processing states are written with underscores, for example `resolving_release`.
- Every transition is checked against an explicit table of valid moves. Skipping states is rejected.
- Every move names who may make it: buyer, seller, either party, admin or server. A stranger touching a trade is rejected.
- Confirm and release are two locked steps, never one. The trade moves to releasing first, so exactly one confirmation can win, then the server pays, then the trade moves to released.
- If the server payment fails, the trade unlocks back to delivered so the buyer can retry. The same unlock pattern guards dispute refund and dispute release.
- A paid trade expires after the escrow window. Expiry is a fact of time, so the expire route needs no sign in, and an expired trade can only be refunded by the admin.

### Pi Payments

- Sign in is Pi Authentication through the official Pi JS SDK. The server verifies the access token with `GET /v2/me` on the Pi Platform API and uses the returned username and uid.
- Mainnet tokens are verified on the Mainnet host and Sandbox tokens on the Testnet host. The server tries Mainnet first, then Testnet, so either sign in works.
- The escrow deposit is a user to app payment verified with `GET /v2/payments/{id}`. It must be developer completed, not cancelled, in the user to app direction, for the exact listing price within 0.0000001 Pi, paid to the SafeTrade wallet, and made by the buyer who is claiming it.
- Binding the payer matters. Without it, anyone who learned another buyer payment identifier could claim that deposit as their own.
- Release and refund are app to user payments created and submitted by the server, signed with the server wallet seed, then completed with Pi using the blockchain transaction identifier.
- If Pi answers that an ongoing payment already exists, the server completes that stuck payment first. When the stuck payment is the same payout being retried, identified by memo, amount and recipient, completing it settles the trade and no second payment is created.
- An ambiguous failure is checked with Pi before the trade is rolled back, so a retry cannot pay twice when the first payment actually landed.
- Admin only Testnet payment routes support the Pi requirement of paying five unique wallets before a Production wallet is approved. They are capped at 5 recipients and 0.1 Pi each, refuse to run without Testnet credentials, and never touch Mainnet.
- Admin diagnostics list incomplete server payments and complete one stuck payment with a given transaction identifier.

### Accounts And Records

- On sign in, `POST /api/register` records the uid and username Pi itself returned, plus the wallet address from the SDK auth response when present. Pi has no endpoint to look a user up by username, so this registry is how the server knows who to pay.
- Trade records store the identifier, title, description, price, seller, buyer, status, the three payment identifiers, dispute reason and timestamps.
- Every state change is written to an append only audit log with time, trade, actor, old state, new state and payment identifier.
- Writes are atomic. The trade file is written to a temporary file and renamed, and a file lock serialises writers inside one instance.
- No passphrase, seed, email or location is stored.

## How It Works

1. The seller signs in with Pi and creates a listing. The server verifies the token, takes the username from Pi, and stores the listing in the listed state.
2. The buyer signs in and pays the listing price into escrow through the Pi SDK. The browser sends only the payment identifier to SafeTrade.
3. The server fetches that payment from the Pi Platform API and checks completion, direction, exact amount, recipient wallet and payer uid. Only a payment that passes every check moves the trade to paid and stamps the payment time.
4. The seller delivers and marks the trade delivered. Only the seller can make that move.
5. The buyer confirms receipt. The trade locks into releasing, the server creates and submits the release payment to the seller, completes it with Pi, and records the release payment identifier as the trade moves to released.
6. Either party can dispute a paid or delivered trade, with a reason of up to 1000 characters that is stored and returned on the trade. The Pi stays held.
7. The admin resolves a dispute by refund or release. Both paths lock the trade first, pay from the server, and unlock back to the disputed state if the payment fails.
8. If the escrow window passes with no delivery, the trade expires and the admin refund path is the only way out.

## Architecture

```mermaid
flowchart LR
  Buyer[Buyer in Pi Browser] -->|Pi sign in and escrow payment| SDK[Official Pi JS SDK]
  Seller[Seller in Pi Browser] -->|Pi sign in and listing| SDK
  SDK --> Web[SafeTrade web page]
  Web --> API[FastAPI app in app/main.py]
  API --> Escrow[Escrow state machine in app/escrow.py]
  API --> Payments[Pi payments in app/pi_payments.py]
  API --> Users[Sign in registry in app/users.py]
  Payments -->|Verify token and payment| Platform[Pi Platform API]
  Payments -->|Submit release and refund| Chain[Pi blockchain through Horizon]
  Escrow --> Store[JSON trade store]
  Escrow --> Audit[Append only audit log]
  Admin[Admin Pi account] -->|Resolve disputes| API
```

The browser is a thin client. It signs the user in, starts the escrow payment, and sends identifiers. Every decision that moves Pi happens in `app/main.py`, `app/escrow.py` and `app/pi_payments.py` on the server.

## Data Flow

```mermaid
sequenceDiagram
  participant Seller
  participant Buyer
  participant Server as SafeTrade server
  participant Pi as Pi Platform API
  participant Admin
  Seller->>Server: Create listing with Pi access token
  Server->>Pi: GET /v2/me to verify the token
  Pi-->>Server: Verified username and uid
  Buyer->>Pi: Pay listing price into escrow
  Buyer->>Server: Send payment identifier
  Server->>Pi: GET /v2/payments/{id}
  Pi-->>Server: Amount, payer, recipient, status
  Server->>Server: Check exact amount, payer, wallet, direction
  Server->>Server: Move trade from listed to paid
  Seller->>Server: Mark delivered
  Buyer->>Server: Confirm receipt
  Server->>Server: Lock trade in releasing state
  Server->>Pi: Create app to user release payment
  Server->>Pi: Submit on chain and complete with transaction id
  Server->>Server: Move trade to released and write audit line
  Buyer->>Server: Or open a dispute instead
  Server->>Server: Hold Pi in disputed state
  Admin->>Server: Resolve by refund or release
  Server->>Pi: Create the payout from the server only
```

## Tech Stack

| Layer | Choice | Why |
|---|---|---|
| Web framework | FastAPI 0.115.6 | Small typed routes, Pydantic validation on every request body, and a test client that exercises the real app |
| Server | Uvicorn 0.34.0 | The standard ASGI server for FastAPI, locally and on Vercel |
| HTTP client | httpx 0.28.1 | Server side calls to the Pi Platform API with explicit timeouts |
| Chain submission | stellar-sdk 12.1.0 | Pi runs on a Stellar based chain, so release and refund transactions are signed and submitted with the Stellar SDK |
| Sign in and payments | Official Pi JS SDK plus Pi Platform API | Pi Authentication only, user to app escrow deposits, app to user releases and refunds |
| Storage | JSON file store with file lock and atomic rename | Deliberately simple for the hackathon scope, with the shared database limit stated plainly below |
| Frontend | Plain HTML, CSS and JavaScript in `app/static/` | No build step, light theme, user content escaped before it reaches the page |
| Tests | pytest 8.3.4 | 48 attack focused tests run in about two seconds |
| Hosting | Vercel | The live app runs at https://safetrade-eight.vercel.app |
| Continuous integration | GitHub Actions on Python 3.12 | Installs `requirements.txt` and runs `python -m pytest tests -q` on pushes to main and pull requests |

## Project Structure

```text
safetrade/
  README.md                  This file
  SECURITY.md                Threat model and the control answering each attack
  LICENSE                    MIT licence
  logo-1024.png              App logo
  requirements.txt           Pinned Python dependencies
  assets/
    cover.svg                Cover image at the top of this README
  app/
    main.py                  FastAPI app, routes, rate limit, security headers
    escrow.py                Escrow state machine, actor checks, audit log
    pi_payments.py           Pi token verification, payment verification, payouts
    users.py                 Registry of Pi verified sign ins
    static/
      index.html             Home page with listings and trade lookup
      privacy.html           Privacy page
      terms.html             Terms page
      style.css              Light theme styles
      app.js                 Pi SDK sign in, listing, buying and trade actions
      logo.png               Logo used by the web page
  tests/
    test_escrow.py           43 escrow, API and attack tests
    test_pi_payments.py      5 Pi payment verification and payout tests
  .github/workflows/ci.yml   Test workflow
```

## Setup

```bash
git clone https://github.com/Sharif899/safetrade.git
cd safetrade
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
SAFETRADE_ADMIN=<your Pi username> .venv/bin/python -m uvicorn app.main:app --port 8002
```

Open http://127.0.0.1:8002. Browsing listings works at once. Creating listings and buying need Pi sign in, which needs the app running inside Pi Browser or the Pi Sandbox with the development URL pointed at your server. Without Pi credentials configured, payment routes refuse safely instead of accepting payments blindly. For example, paying when the app wallet is not configured returns 503.

Run the tests with no Pi credentials at all:

```bash
.venv/bin/python -m pytest tests/ -q
```

## Environment Variables

Names only. Values live in the server environment and are never committed. The Pi API key and wallet seed are server only secrets.

| Variable | Purpose |
|---|---|
| `SAFETRADE_ADMIN` | Pi username of the dispute admin, the app owner. Compared without regard to case |
| `PI_NETWORK_API_KEY` | Pi Platform API key, server only |
| `PI_WALLET_SEED` | Seed of the SafeTrade app wallet, server only |
| `PI_APP_WALLET` | Public address of the SafeTrade app wallet. Payments are refused when it is missing |
| `PI_NETWORK` | `mainnet` or `testnet`. Default `mainnet` |
| `PI_API_BASE` | Pi Platform API base URL. Default `https://api.minepi.com` |
| `PI_TESTNET_API_BASE` | Testnet Platform API base URL. Default `https://api.testnet.minepi.com` |
| `PI_VALIDATION_KEY` | Pi domain ownership key served at `/validation-key.txt` |
| `PI_TESTNET_API_KEY` | Staging app API key for the admin Testnet payment routes |
| `PI_TESTNET_WALLET_SEED` | Staging app wallet seed for the admin Testnet payment routes |
| `SAFETRADE_ESCROW_DAYS` | Days before a paid trade expires. Default 7 |
| `SAFETRADE_DATA_DIR` | Directory for the JSON stores. On Vercel the stores live under `/tmp` because the deployment filesystem is read only |
| `SAFETRADE_DATA` | Path to the trade store. Default `data/trades.json` under the data directory |
| `SAFETRADE_AUDIT` | Path to the audit log. Default `audit.jsonl` under the data directory |
| `SAFETRADE_LOCK` | Path to the writer lock file. Default `trades.lock` under the data directory |
| `SAFETRADE_USERS` | Path to the sign in registry store |

## API Examples

Every mutating call carries the Pi access token as a bearer token. The server verifies it and derives the actor from Pi. The client never sends a username as proof of identity.

Create a listing:

```bash
curl -X POST https://safetrade-eight.vercel.app/api/listings \
  -H "Authorization: Bearer <Pi access token>" \
  -H "Content-Type: application/json" \
  -d '{"title":"Example item","description":"What is being sold","price_pi":1.5}'
```

Response shape, status 201:

```json
{
  "listing": {
    "id": "st-0123456789",
    "title": "Example item",
    "description": "What is being sold",
    "price_pi": 1.5,
    "seller": "sellername",
    "buyer": null,
    "status": "listed",
    "escrow_payment_id": null,
    "release_payment_id": null,
    "refund_payment_id": null,
    "dispute_reason": null,
    "created_at": 0.0,
    "updated_at": 0.0,
    "paid_at": null
  }
}
```

Pay into escrow after completing the user to app payment in the Pi SDK:

```bash
curl -X POST https://safetrade-eight.vercel.app/api/trades/<trade id>/pay \
  -H "Authorization: Bearer <Pi access token>" \
  -H "Content-Type: application/json" \
  -d '{"payment_id":"<Pi payment identifier>"}'
```

The server verifies that payment with Pi before answering. A fake identifier, a wrong amount, a cancelled payment, an app to user payment, or another buyer payment is rejected with 400 and the trade does not move.

Confirm receipt, which makes the server release the Pi to the seller:

```bash
curl -X POST https://safetrade-eight.vercel.app/api/trades/<trade id>/confirm \
  -H "Authorization: Bearer <Pi access token>"
```

Other routes:

| Method | Path | Who | What it does |
|---|---|---|---|
| GET | `/` | Anyone | Home page |
| GET | `/privacy` | Anyone | Privacy page |
| GET | `/terms` | Anyone | Terms page |
| GET | `/health` | Anyone | Service name, listed count and total trade count |
| GET | `/validation-key.txt` | Pi | Domain ownership key, or 404 when not set |
| POST | `/api/register` | Signed in user | Record the Pi verified uid, username and wallet address |
| GET | `/api/listings` | Anyone | Open listings, newest first |
| POST | `/api/listings` | Seller | Create a listing, status 201 |
| GET | `/api/trades/{trade_id}` | Anyone | One trade record |
| POST | `/api/trades/{trade_id}/pay` | Buyer | Verify escrow payment and move the trade to paid |
| POST | `/api/trades/{trade_id}/deliver` | Seller | Mark a paid trade delivered |
| POST | `/api/trades/{trade_id}/confirm` | Buyer | Confirm receipt and trigger the server release |
| POST | `/api/trades/{trade_id}/dispute` | Buyer or seller | Open a dispute with a stored reason |
| POST | `/api/trades/{trade_id}/resolve-refund` | Admin | Refund the buyer from escrow |
| POST | `/api/trades/{trade_id}/resolve-release` | Admin | Release the Pi to the seller |
| POST | `/api/trades/{trade_id}/cancel` | Seller | Cancel an unpaid listing |
| POST | `/api/trades/{trade_id}/expire` | Anyone | Mark a paid trade expired after the escrow window |
| POST | `/api/admin/testnet-payments` | Admin | Capped Testnet app to user payments for wallet approval |
| GET | `/api/admin/incomplete-payments` | Admin | List incomplete server payments from Pi |
| POST | `/api/admin/complete-payment` | Admin | Complete one stuck payment with its transaction identifier |

Errors are JSON with a `detail` field. Sign in failures return 401, wrong actor returns 403, invalid moves return 400, missing trades return 404, rate limiting returns 429, unconfigured wallet or Testnet credentials return 503, and a failed Pi payout returns 502 after the trade unlocks for a retry.

## Security

SafeTrade holds real Pi, so the full threat model lives in [SECURITY.md](SECURITY.md). The controls implemented in code are:

- **Verified actor.** Every mutating call carries a Pi access token. The server verifies it with the Pi Platform API and uses the returned username as the actor. The client never names the actor.
- **Verified deposit.** The escrow payment is checked server side for completion, cancellation state, direction, exact amount, recipient wallet and payer uid before the trade moves to paid.
- **No replay.** A payment identifier is checked against the escrow, release and refund fields of every trade. Reuse is rejected.
- **Server only release.** There is no endpoint that lets a client create a release or refund. Only the server pays, signed with the server wallet seed.
- **Actor rules per move.** Only the buyer confirms, only the seller delivers or cancels an unpaid listing, either party disputes, and only the admin resolves. The admin comparison ignores case, so a lookalike username cannot become admin by changing case.
- **Race safe payouts.** Confirm, dispute refund and dispute release lock the trade in a processing state first. Five concurrent confirms in the test suite produce exactly one release.
- **Paid trades cannot be cancelled.** Cancelling a paid trade would trap the Pi, so the state machine refuses it.
- **Price sanity.** Finite positive prices only, capped at 100,000,000 Pi, with title and description length caps.
- **Fail closed configuration.** When the app wallet is not configured, no payment is accepted at all, rather than accepting one without checking the recipient.
- **Path safety.** Payment identifiers and usernames are quoted or validated before they reach a Pi API URL, so a crafted value cannot walk the API path.
- **Atomic writes and audit.** File lock, write to temporary file, rename, and an append only audit line for every move.
- **Rate limiting.** 30 mutating calls per minute per IP address.
- **Security headers.** Content Security Policy with frame ancestors limited to Pi domains, HSTS with a two year max age, `nosniff`, and a strict referrer policy on every response.
- **No secrets in the client.** The API key and wallet seed live only in server environment variables. Error text from Pi is scrubbed of the API key before it is returned.
- **Passphrase safety.** The server never asks for, receives or stores a 24 word passphrase, and the home page warns users never to share one.

## Testing

```bash
.venv/bin/python -m pytest tests/ -q
```

48 tests passed on the latest local rerun, with 2 library deprecation warnings and no failures. The suite is attack focused. Each test is something a real attacker would try, and all of them must fail except the honest happy path.

Coverage by area:

- Happy path release created by the server, and proof that no client release endpoint exists.
- Fake payment identifier, wrong amount, replayed payment identifier, another buyer payment, and cancelled or app to user payments presented as deposits.
- Stranger confirming, seller confirming their own sale, buyer marking delivered, skipping states, and double confirmation.
- Dispute holding the Pi, non admin resolution attempts, admin refund, admin release, and dispute reason storage.
- Paid trade cancellation by seller and by buyer, and seller only cancellation of an unpaid listing.
- NaN, infinite and negative prices, payment with no app wallet configured, and crafted usernames.
- Concurrent confirms paying the seller exactly once, payment failure unlocking the trade for retry, retry of the same payout not paying twice, and completion reusing the linked blockchain transaction.
- Expired trade refund, audit log recording every move, sign in registration, bad token rejection, health route, validation key route, Content Security Policy, and the Sandbox aware SDK sign in.
- Admin Testnet payments: admin only, credentials required, five recipients, sign in requirement, wallet address recipients, address shape checks and caps.

The continuous integration workflow runs the same suite on Python 3.12 for every push to main and every pull request.

## Judge Route

A two minute route through the live app and the code:

1. Open https://safetrade-eight.vercel.app and read the five step escrow explanation. Note the passphrase warning.
2. Browse the open listings without signing in, then sign in with Pi.
3. Create a listing as a seller. From a second Pi account, buy it and watch the Pi sit in escrow after the server verifies the deposit.
4. Mark the item delivered as the seller, confirm receipt as the buyer, and watch the server release the Pi to the seller.
5. On a second test trade, open a dispute instead and see the Pi stay held for admin resolution.
6. Read [SECURITY.md](SECURITY.md) for the threat model, then run `.venv/bin/python -m pytest tests/ -q` and check the 48 passing tests.
7. Read `app/escrow.py` for the state machine and `app/pi_payments.py` for deposit verification and the server only payout.

## Roadmap

- Move the trade, user and audit stores to a shared database with row locking before real Mainnet money moves at scale.
- Add a small admin panel with more than one admin and a second approval for large releases.
- Move rate limiting to a shared store so it holds across serverless instances.
- Add a payout retry queue so a release is retried cleanly if the Pi API is briefly down, using the recorded payment identifier to verify movement on chain.
- Verify the app wallet against the connected outgoing wallet and saved seed before large value moves.

## Limits

These limits are stated plainly because SafeTrade holds money.

- Before real Mainnet money at scale, the trade store needs a shared database with row locking instead of a per instance file store. On Vercel the JSON stores live in `/tmp`, which is per serverless instance. Locks and payment reuse checks do not span instances, and records can be lost on a cold start. Until the shared database lands, the payout memo naming the trade plus the Pi rule of one ongoing payment are the guard against a double release.
- Dispute resolution is admin mediated by design, with a single admin Pi username. Response time depends on the admin, and a production deployment should use more than one admin with a second approval for large releases.
- Rate limiting is in memory per process. Behind multiple serverless instances it should move to a shared store.
- The app wallet must be verified against the connected outgoing wallet before large value moves.
- SafeTrade records payment identifiers on every movement so Pi movement can be verified on chain even if a local record is lost, but it is not a substitute for the shared database.

## Contributing

Issues and pull requests are welcome. Keep the security bar where it is:

1. Every new state move needs an actor rule, a valid transition entry and an audit line.
2. Every new attack you can think of needs a test that proves it fails.
3. Never add a client route that creates a release or refund. The server pays, always.
4. Never commit a Pi API key, wallet seed, validation key or access token. Environment variable names belong in this README, values belong in the server environment only.
5. Run `.venv/bin/python -m pytest tests/ -q` before opening a pull request and report the exact pass count.

## Licence

MIT. See [LICENSE](LICENSE). Copyright 2026 Sherif Olabode.
