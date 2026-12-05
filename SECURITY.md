# SafeTrade security

SafeTrade holds real Pi in escrow. If it is hacked, real Pi is stolen.
This document states the threat model and the controls that answer it.
Nothing here is a claim; every control has a test in tests/test_escrow.py.

## Threat model

| Attack | Control |
|---|---|
| A stranger calls confirm, deliver, or resolve on a trade that is not theirs | Every mutating call carries a Pi access token. The server verifies it with the Pi Platform API and uses the verified username as the actor. The escrow state machine checks the actor against the buyer, seller, or admin for that move. A stranger gets 403. |
| A buyer fakes a payment to get a trade marked paid | The escrow deposit is verified server side against the Pi Platform API (GET /v2/payments/{id}) before the trade moves to paid: the payment must be completed, the amount must match the listing price exactly, and it must be paid to the SafeTrade wallet. A fake or wrong amount paymentId is rejected. |
| A buyer replays a paymentId to pay twice or to get Pi released twice | A paymentId can only be used once across all trades. The escrow store checks every paymentId against all three payment fields before accepting it. A replay is rejected. |
| A buyer or seller releases the Pi to themself | There is no client endpoint that creates a release. The release is created by the SERVER (create_app_payment, signed with the server wallet seed) and only when the buyer confirms receipt. Confirm and release are one atomic move, so the Pi and the record can never disagree. |
| A seller confirms their own sale to release Pi to themself | Confirm requires the actor to be the buyer. A seller confirming gets 403. |
| A non admin resolves a dispute to steal the escrow | Dispute resolution (refund or release) requires the actor to be the admin (SAFETRADE_ADMIN, the app owner Pi username). Anyone else gets 403. |
| A buyer pays and the seller never delivers, so the Pi is stuck | A paid trade expires after 7 days (SAFETRADE_ESCROW_DAYS). An expired trade can only be refunded to the buyer, by the admin. |
| Two requests release the same trade at once | Writes are serialised with a file lock and are atomic (write to temp, rename). Only one writer can move a trade at a time, and a released trade cannot move again. |
| A listing is created with a fake price or a huge description | Pydantic validation caps title (120), description (1000), and requires a positive price. The server rechecks price on payment. |
| Spam or brute force on the API | 30 mutating calls per minute per IP. |
| A stolen token or a leaked secret | Pi API key and wallet seed live only in server env vars. They are never sent to the client, never logged, never committed. The client only ever sees a Pi access token (short lived) and payment identifiers. |
| Cross site scripting through a listing title | The frontend escapes all user content before inserting it into the page. Content Security Policy blocks inline scripts and foreign sources. |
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
