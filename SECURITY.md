# SafeTrade security

SafeTrade holds real Pi in escrow. If it is hacked, real Pi is stolen.
This document states the threat model and the controls that answer it.
Nothing here is a claim; every control has a test in tests/test_escrow.py.
There are 48 tests. The first 17 cover the obvious attacks. The next
14 cover the attacks an attacker thinks of after the first 17, and the
remaining 17 cover later hardening and regression cases.

## Threat model

| Attack | Control |
|---|---|
| A stranger calls confirm, deliver, or resolve on a trade that is not theirs | Every mutating call carries a Pi access token. The server verifies it with the Pi Platform API and uses the verified username as the actor. The escrow state machine checks the actor against the buyer, seller, or admin for that move. A stranger gets 403. |
| A buyer fakes a payment to get a trade marked paid | The escrow deposit is verified server side against the Pi Platform API (GET /v2/payments/{id}) before the trade moves to paid: the payment must be completed, the amount must match the listing price exactly, and it must be paid to the SafeTrade wallet. A fake or wrong amount paymentId is rejected. |
| A buyer replays a paymentId to pay twice or to get Pi released twice | A paymentId can only be used once across all trades. The escrow store checks every paymentId against all three payment fields before accepting it. A replay is rejected. |
| A buyer or seller releases the Pi to themself | There is no client endpoint that creates a release. The release is created by the SERVER (create_app_payment, signed with the server wallet seed) and only when the buyer confirms receipt. The client never creates a release payment. |
| A seller confirms their own sale to release Pi to themself | Confirm requires the actor to be the buyer. A seller confirming gets 403. |
| A non admin resolves a dispute to steal the escrow | Dispute resolution (refund or release) requires the actor to be the admin (SAFETRADE_ADMIN, the app owner Pi username). Anyone else gets 403. The admin comparison is case insensitive, so no lookalike username can become admin by changing case. |
| A buyer pays and the seller never delivers, so the Pi is stuck | A paid trade expires after 7 days (SAFETRADE_ESCROW_DAYS). An expired trade can only be refunded to the buyer, by the admin. |
| Two confirms race and the seller is paid twice | Confirm is two locked steps, not one. delivered -> releasing locks the trade (only one confirm can win), then the server creates the payment, then releasing -> released. Five concurrent confirms result in exactly one release and four rejections. If the payment fails, the trade unlocks back to delivered for a retry. The same two step lock guards dispute resolution (disputed -> resolving_release -> resolved_release, disputed/expired -> refunding -> resolved_refund). |
| A seller cancels a paid trade to lock the buyer's Pi forever | A paid trade can NEVER be cancelled. Cancelling a paid trade would lock the escrowed Pi with no refund path, so the state machine refuses it. Only the seller can cancel, and only a listing with no Pi in it. |
| A NaN or infinite price defeats the amount check | A NaN price passes a plain `price <= 0` check (NaN comparisons are false) and defeats the amount comparison. Prices are rejected unless they are finite, positive, and at most 100,000,000 Pi. |
| The app wallet is not configured, so payment verification cannot check the recipient | If PI_APP_WALLET is not set, no payment is accepted at all (503), rather than accepting one blindly. The verifier also refuses an empty expected recipient. |
| A crafted username walks the Pi API path | Usernames are validated (letters, digits, underscore, 1 to 60) before they reach a URL. A username with path characters or shell characters is rejected. |
| Two requests release the same trade at once | Writes are serialised with a file lock and are atomic (write to temp, rename). Only one writer can move a trade at a time, and a released trade cannot move again. |
| A listing is created with a fake price or a huge description | Pydantic validation caps title (120), description (1000), and requires a positive price. The server rechecks price on payment. |
| Spam or brute force on the API | 30 mutating calls per minute per IP. |
| A stolen token or a leaked secret | Pi API key and wallet seed live only in server env vars. They are never sent to the client, never logged, never committed. The client only ever sees a Pi access token (short lived) and payment identifiers. |
| Cross site scripting through a listing title or dispute reason | The frontend escapes all user content before inserting it into the page. Content Security Policy blocks inline scripts and foreign sources. |
| A man in the middle | HTTPS only, HSTS (max age 63072000, includeSubDomains, preload), X Content Type Options nosniff, Referrer Policy strict origin when cross origin, CSP frame ancestors limited to Pi domains. |

## What is stored

- Trade records: id, title, description, price, seller, buyer, status,
  payment identifiers, dispute reason, timestamps.
- Audit log (data/audit.jsonl): append only. Every state change records
  time, trade id, actor, old state, new state, paymentId.
- Nothing else. No passphrase, no seed, no email, no location.

## What is NOT done

- The server never asks for, receives, or stores a 24 word passphrase.
- The wallet seed never leaves the server environment.
- The client never creates a release payment and never supplies a wallet
  address. Wallet addresses are looked up server side from the Pi
  Platform API by username.

## Known limits (honest)

- Trade records live in a JSON file (data/trades.json). That is fine for
  a hackathon demo and for low volume, but a production deployment
  should move to Postgres with row level locking and a proper queue for
  the release payment, so a release is retried if the Pi API is briefly
  down. The payment identifier is recorded on every payment so the Pi
  movement can always be verified on chain even if the local record is lost.
- The dispute admin is a single Pi username (SAFETRADE_ADMIN). A
  production deployment should use a small admin panel with more than
  one admin and a second approval for large releases.
- Rate limiting is in memory per process. Behind multiple serverless
  instances it should move to a shared store.
- On Vercel the JSON stores live in /tmp, which is per serverless
  instance: locks and payment reuse checks do not span instances and
  records can be lost on a cold start. Before real Mainnet money, the
  stores must move to a shared database with row locking. Until then
  the payout memo naming the trade plus Pi's one ongoing payment rule
  is the guard against a double release.
