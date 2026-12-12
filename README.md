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

`op` commands used (2.43.0): `environment create -` / `environment delete -` (name / id as JSON on stdin),
`environment list`, `environment secret create|edit <NAME> - --environment <id>` (`{"value": ...}` on stdin;
concealed by default), `environment secret get <NAME> --environment <id> --reveal --format=json` (dotenv
fallback), `environment secret list <id>` (no `--reveal`), `item get <item> --otp --vault <OP_VAULT>`.

## Env vars (names only)

`HALLPASS_MODE`, `XAI_API_KEY`, `GROK_MODEL` (default `grok-4.7`), `OP_SERVICE_ACCOUNT_TOKEN` (optional),
`HALLPASS_OP_VAULT` (despite the name: the id of the 1Password **Environment** "Santa's Vault" that holds the
master `CARD` / `TRACKING` / `STORE_PASSWORD`), `HALLPASS_STORE_ITEM` (item with the store TOTP, default name
"North Pole Store"), `OP_VAULT` (the 1Password **vault** holding the demo items, default `Hall Pass Demo`),
`HALLPASS_APPROVAL_SECRET`, `NTFY_SERVER` (default `https://ntfy.sh`), `NTFY_TOPIC`, `NTFY_REPLY_TOPIC`,
`STORE_URL`, and for the demo store in real mode only `STORE_PASSWORD` / `STORE_TOTP_SEED` (default: the fake
constants the seed script writes into 1Password).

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

## Live mode setup

1. **Sign `op` in yourself** (desktop-app integration), or `export OP_SERVICE_ACCOUNT_TOKEN=...` for a
   service account that can create Environments and write to the demo vault. Hall Pass never signs in.
2. **Seed 1Password** (idempotent, fake values only; prints ids and names, never values):
   ```bash
   .venv/bin/python scripts/seed_demo_vault.py
   ```
   It creates the vault `OP_VAULT` ("Hall Pass Demo"), the Login item "North Pole Store" (fake password +
   TOTP seeded with `FAKE_TOTP_SEED`, matching the local store), the item "North Pole Card", and the
   Environment "Santa's Vault" with `CARD` / `TRACKING` / `STORE_PASSWORD`. Items are built from
   `op item template get` and piped to `op item create --vault <vault> -`, so values never touch argv.
   Re-run it after a real-mode demo to reset the Grinch-rotated `CARD`.
3. **Export what it printed**, plus Grok:
   ```bash
   export HALLPASS_OP_VAULT=<environment id>  HALLPASS_STORE_ITEM="North Pole Store"  OP_VAULT="Hall Pass Demo"
   export XAI_API_KEY=...   # optional GROK_MODEL (default grok-4.7)
   ```
4. **`make live-check`** runs `scripts/live_check.py` with `HALLPASS_MODE=real` and prints PASS / FAIL / SKIP
   per step, never a value: env/auth booleans; create a pass Environment and write a secret; read it back
   (match yes/no); a subset sub-pass (superset denied); rotate the demo card in 1Password and confirm the
   in-process local store gives the old key 401 and the new key 200; delete everything (cascade) and
   confirm it is gone from `op environment list`; one Grok function call holding only a pass id (prints the
   model and tool name; this one call bills, `LIVE_CHECK_SKIP_GROK=1` skips it); and, if seeded, a store
   login with the password from the Environment plus a TOTP from `op item get --otp`. Steps 2-6 use a
   throwaway source Environment, and a `finally` block deletes anything left behind. Exits 1 on any FAIL.
5. Then `HALLPASS_MODE=real make dev` for the dashboard run.

With an LLM present the chief plans through function calls (`plan_gift`, `finish`, and `request_pass` /
`sub_pass` / `revoke_pass` when given its own pass) and the gift elf shops through `buy_gift` /
`ask_approval` / `list_catalog` (`agents/tools.py`). Tool arguments are ids, names and amounts; tool results
carry ids and statuses only; the loop is capped at 8 model calls; any Grok error falls back to the script.
The delivery elf stays scripted on purpose: it is the naive elf the Act 3 injection fools.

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
