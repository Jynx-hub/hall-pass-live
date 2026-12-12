# Hall Pass

**Santa brings one gift; your AI elves get the rest, and they only hold your keys while they're working.**

Built for the 1Password x Grok "Santa's Agenthon" (Dec 12 2026, SF). The mission was *"Build an agent
that helps save Christmas. Give it access to what it needs. Keep the rest locked down."* Hall Pass is the
"keep the rest locked down" half: a broker that gives each AI elf a **pass**, a temporary 1Password
Environment holding only the keys that elf's job needs. The pass is deleted when the job is done.

## Architecture

```
                 ┌──────────────── Grok (grok-4.7 via api.x.ai) ────────────────┐
                 │  sees: wishlist, pass_ids, redacted tool results. No secrets.  │
                 └───────────────▲───────────────────────────▲───────────────────┘
                                 │                           │
                         ┌───────┴───────┐           ┌───────┴───────┐      ┌──────────────┐
                         │  chief elf    │──hires──▶ │   gift elf    │      │ delivery elf │
                         │ (plans)       │──hires──────────────────────────▶│ (scripted)   │
                         └───────┬───────┘           └───────┬───────┘      └──────┬───────┘
                          pass_id│                   pass_id │ buy()        pass_id│ track() / request_key()
                                 ▼                           ▼                     ▼
  ┌──────────────────────────────────────── Hall Pass broker (:8000) ───────────────────────────────────┐
  │ passes.py  pass tree: subset-only sub-passes, TTL, cascade revoke                                    │
  │ grinch.py  out-of-pass key request ⇒ revoke (cascade) + rotate key + re-key store                     │
  │ ntfy.py    phone approval (ntfy action buttons) + dashboard fallback                                  │
  │ approvals_token.py  HMAC approval token minted only after you approve                                │
  │ receipts.py  SQLite log, no values · redact.py  scrubs every outbound event/message                    │
  └───────┬───────────────────────────────┬──────────────────────────────┬───────────────────────────────┘
          │ op CLI (values on stdin only)  │ login (password + TOTP),     │ events (poll)
          ▼                                │ purchase, track              ▼
  ┌─────────────────────────┐              ▼                      ┌──────────────────────┐
  │ 1Password               │   ┌──────────────────────────┐      │ dashboard (vanilla   │
  │  Santa's Vault (source) │   │ North Pole Gift Shop     │      │ JS): acts, cards,    │
  │  + one Environment per  │   │ (:8001) $50 limit, HMAC  │      │ pass tree, Grinch's  │
  │    live pass            │   │ approvals, key hashes    │      │ view, receipts       │
  └─────────────────────────┘   └──────────────────────────┘      └──────────────────────┘
```

**How the pieces talk.** Elves only ever hold a `pass_id` and call three broker tools: `buy`, `track`,
`request_key`. The broker reads the needed secret from that pass's 1Password Environment, does the work
(it logs in to the store with password + TOTP itself), and returns a redacted result. The store keeps only
SHA-256 hashes of the card and tracking keys, which Hall Pass registers over an HMAC-authenticated admin
endpoint. Purchases over $50 need an HMAC approval token that Hall Pass mints only after your phone (ntfy)
or the dashboard says yes. Every step is written to the receipts log and emitted as an event that the CLI
and the dashboard both render.

## The decisions (why it's built this way)

| Decision | Why |
|---|---|
| **Secrets live in 1Password, not the prompt** | A prompt can be stolen by injection; a pass can't be talked into more keys. The model sees pass ids only, and `GuardedLLM` refuses to send any message that contains a known secret. |
| **Passes expire** | Access that ends with the job can't be abused tomorrow. Every pass has a TTL, a child can't outlive its parent, and expiry deletes the Environment. |
| **Passes only shrink** | A helper can never hold more than the elf that hired it. Sub-pass keys must be a subset and limits must be `<=` the parent's. Anything else is denied and logged. |
| **The store needs a signed approval, not the elf's word** | Elves can be fooled; an HMAC signature minted after your tap can't be faked. The token binds order id + amount + expiry, so tampering or replaying fails. |
| **The elf never sees the 2FA code** | Hall Pass logs in for it; there's nothing to leak. The TOTP comes from `op item get --otp` straight into the login call. |
| **Rotate, not just revoke** | Revoking stops the elf; rotating makes anything it already copied worthless. The new value goes to 1Password over stdin, live passes that still need it are updated, and the store is re-keyed so the old key gets 401. |
| **Receipts have no secrets** | You can replay everything and leak nothing. Secret-shaped fields are refused and every value is scrubbed against a registry of known secrets. |
| **One tap revokes the whole tree** | Every helper's access hangs off the pass that hired it. Revoking the root revokes every descendant. |

## Mock vs real mode

| | `HALLPASS_MODE=mock` (default) | `HALLPASS_MODE=real` |
|---|---|---|
| 1Password | `MockOpClient`: in-memory Environments, obviously fake values | `RealOpClient`: `op` CLI 2.43.0; values go over stdin only, never argv, never logged |
| Planner / gift elf | deterministic script | Grok (`grok-4.7`) via the OpenAI SDK at `https://api.x.ai/v1`, if `XAI_API_KEY` is set |
| Phone approval | simulated buzz, then auto-approve (dashboard buttons can beat it) | ntfy push with Approve/Deny action buttons, reply topic polled; dashboard fallback |
| Keys / network | none needed | `op` signed in, xAI key, ntfy topics |

`op` commands used: `environment create|delete`, `environment secret create|edit <NAME> - --environment <id>`
(JSON on stdin), `environment secret get --reveal --format=json`, `environment secret list`, `item get --otp`.

## Env vars (names only)

`HALLPASS_MODE`, `XAI_API_KEY`, `GROK_MODEL` (default `grok-4.7`), `OP_SERVICE_ACCOUNT_TOKEN` (optional),
`HALLPASS_OP_VAULT` (id of the 1Password Environment that holds the master `CARD` / `TRACKING` /
`STORE_PASSWORD`), `HALLPASS_STORE_ITEM` (item with the store TOTP), `HALLPASS_APPROVAL_SECRET`,
`NTFY_SERVER` (default `https://ntfy.sh`), `NTFY_TOPIC`, `NTFY_REPLY_TOPIC`, `STORE_URL`.

Set them in your shell. This repo never uses `.env` files.

## Quickstart

```bash
make venv        # uv venv --python 3.11 .venv + deps (falls back to python3.11 -m venv)
make test        # pytest, mock mode
make demo        # whole 3-act story in the terminal, mock mode, no keys, exits 0
make leakcheck   # runs the demo with known fake secrets, scans stdout/logs/DB/events
make dev         # dashboard http://localhost:8000 + store :8001  (ports taken? make dev PORT=8100 STORE_PORT=8101)
make replay      # replay the receipts DB from the last dashboard run
```

Layout: `hallpass/` (broker, passes, op client, grinch, ntfy, receipts, story), `agents/` (chief, gift,
delivery elves, Grok client), `store/` (demo store + client), `dashboard/`, `tests/`, `scripts/leakcheck.py`.

## Judging criteria map

| Criterion | Where to look |
|---|---|
| **Use of 1Password** | Every pass is a real 1Password Environment, created and deleted per job (`hallpass/op_client.py`, `passes.py`). Rotation writes new values via `op environment secret edit` on stdin. Store 2FA comes from `op item get --otp`. |
| **Use of Grok** | `grok-4.7` writes the chief's plan and drives the gift elf through tool calls (`agents/`). It never sees a secret, and `GuardedLLM` enforces that at the wire. |
| **Technical execution** | Subset-only pass tree, cascade revoke, TTL, HMAC approvals, TOTP login, rotate-on-alarm, receipts. Tests cover all of it, plus a full-demo leak check. |
| **Creativity** | A 3-act Christmas story with a prompt injection hidden in a tracking note, a "Grinch's view" panel and a decision card at each security moment. |
| **Usefulness / fit** | It's the exact pattern any agent needs for "give it access, keep the rest locked down": scoped, expiring, revocable, approvable, auditable. |
| **Wow** | A phone buzz approves a $120 gift live. The Grinch steals nothing but a dead pass id, the old card 401s, and one tap turns the whole tree red. |
