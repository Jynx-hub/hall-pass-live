# TASKS: branch plan for today (deadline 4:30 PM PT)

Mock mode already runs end to end (`make test && make demo && make leakcheck`). Each branch upgrades one
piece to real mode **in its own files only**. Find your work with:

```bash
grep -rn 'TODO(feat/<your-branch>)' --include=*.py --include=*.js .
```

Worktrees: `git worktree add ~/hall-pass-live-worktrees/<name> -b feat/<name>` from `~/hall-pass-live`.
Then `cd` in and run `make venv`.

## Checkpoints (PT)

| Time | Checkpoint |
|---|---|
| 1:45 | Skeleton pulled into every worktree; `make test` green everywhere |
| 2:30 | OTP + approval + real Environments working |
| 3:00 | Grinch rotate + Grok elves working |
| 3:15 | Merge to `main`, full run-through on the dashboard |
| 3:30 | **Hard freeze**, record the backup video (DEMO.md shot list) |
| 4:00 | README final, repo public (Steven's call) |
| 4:15 | Submit (deadline 4:30) |

## Merge rules

1. `git fetch && git rebase main` before merging. Never merge-commit main into your branch.
2. `make test && make demo && make leakcheck` must be green on the rebased branch.
3. Touch only your owned files. Shared files get their own small PR to `main`.
4. **No `git push` until Steven OKs it.** Follow `AGENTS.md`.

---

## Shrithik

### feat/store-otp-approval — `~/hall-pass-live-worktrees/store-otp-approval`
- **Owns:** `store/app.py`, `store/client.py`, `hallpass/approvals_token.py`, `hallpass/totp.py`, `tests/test_store.py`
- **Do:** harden the store for real mode. The demo store's login must match the 1Password item
  (`HALLPASS_STORE_ITEM`: password `fake-store-pw-ho-ho-ho` + TOTP seed `FAKE_TOTP_SEED`). Optional: a tiny
  store HTML page showing orders.
- **Done when:** TOTP login works with a code from `op item get $HALLPASS_STORE_ITEM --otp`; over-$50
  purchases need a valid token; tampered or expired tokens fail; tests are green.
- **Contract:**
  - `approvals_token.mint(order_id, amount_cents, ttl=120, secret=None, now=None) -> str`
  - `approvals_token.verify(token, order_id, amount_cents, secret=None, now=None) -> (ok: bool, reason: str)`
  - `approvals_token.admin_header(purpose="admin") -> str` (header `X-Hallpass-Admin`)
  - `totp.code_for(seed, at=None) -> str`, `totp.verify(seed, code) -> bool`
  - Endpoints: `POST /login {username,password,otp}` → `{session}` · `POST /purchase` (Bearer session,
    `X-Card-Key`) → 200 / 401 / 402 `approval_required:<reason>` · `GET /track/{order_id}` (`X-Tracking-Key`) ·
    `POST /admin/register-key {name, sha256}` · `POST /admin/carrier-note {order_id, note}`
  - Env: `HALLPASS_APPROVAL_SECRET` (shared by broker and store; `make dev` generates one per run), `STORE_URL`

### feat/ntfy-approvals — `~/hall-pass-live-worktrees/ntfy-approvals`
- **Owns:** `hallpass/ntfy.py`, `tests/test_ntfy.py`
- **Do:** make the real phone flow solid: switch reply polling to the `/json` stream; make sure the action
  buttons work in the ntfy iOS/Android app; add message icon/tags.
- **Done when:** with `HALLPASS_MODE=real NTFY_TOPIC=… NTFY_REPLY_TOPIC=…`, tapping Approve on the phone
  completes Act 2 within ~2s. The dashboard buttons still work as a fallback.
- **Contract:**
  - `ApprovalBook.open(req_id, info)`, `.resolve(req_id, "approve"|"deny", via) -> bool`, `.wait(req_id, timeout)`, `.pending()`
  - `Approver.request(req_id, title, message)`; `Approver.wait(req_id, book, timeout) -> {"decision","via",...} | None`
  - Reply body format: `approve:<req_id>` / `deny:<req_id>`
  - Env: `NTFY_SERVER`, `NTFY_TOPIC`, `NTFY_REPLY_TOPIC`. Messages never contain secrets.

### feat/dashboard-story — `~/hall-pass-live-worktrees/dashboard-story`
- **Owns:** `dashboard/index.html`, `dashboard/app.js`, `dashboard/style.css`, `hallpass/cards.py`, `tests/test_dashboard.py`
- **Do:** polish for the stage: bigger act banners, SVG pass tree with animated edges, a "phone buzz"
  animation, and a pause on each card. Keep it readable from the back of the room.
- **Done when:** a full run on `make dev` looks great at 1440px and on a projector; tests are green.
- **Contract (events from `GET /api/events?since=<seq>` → `{run, events:[...]}`):**
  `act{act,title,subtitle}` · `card{id,title,body}` · `log{kind,actor,pass_id,msg,...}` ·
  `tree{passes:[{pass_id,holder,keys,limits,parent_id,expires_at,status,children}]}` ·
  `approval_pending{req_id,holder,item,amount_cents,order_id,pass_id}` · `approval_resolved{req_id,decision,via}` ·
  `purchase{...}` · `grinch{pass_id,requested_key,revoked,rotated,holder}` ·
  `grinch_view{pass_id,status,holder,got,secret_values,keys_usable}` · `receipt_replay{id,kind,actor,pass_id,line}` · `story_done{ok}`.
  Actions: `POST /api/story/start`, `POST /api/approvals/{req_id}/{approve|deny}`, `POST /api/revoke/{pass_id}`,
  `POST /api/replay`, `GET /api/state`, `GET /api/receipts`.

## Steven

### feat/op-environments — `~/hall-pass-live-worktrees/op-environments`
- **Owns:** `hallpass/op_client.py`, `hallpass/passes.py`, `tests/test_passes.py`
- **Do:** confirm the `op` 2.43.0 JSON field names (id / value / list shape) and fix the TODOs. Create the
  source Environment ("Santa's Vault") with `CARD`, `TRACKING`, `STORE_PASSWORD` (fake demo values), plus the
  store item with the TOTP.
- **Done when:** `HALLPASS_MODE=real make demo` creates one Environment per pass and deletes them all by the
  end (`op environment list` shows only Santa's Vault). No value ever appears in argv.
- **Contract:** `OpClient`: `create_environment(name)->id`, `delete_environment(id)`,
  `create_secret(env_id,name,value)`, `edit_secret(env_id,name,value)`, `get_secret(env_id,name)->str`,
  `list_secrets(env_id)->[names]`, `get_otp(item)->str`, attrs `source_env_id`, `store_item`.
  `PassManager.issue_root/issue_sub/revoke/expire_due/read_secret/tree`; raises `SubsetViolation`, `PassInactive`, `KeyNotOnPass`.
  Env: `HALLPASS_MODE`, `HALLPASS_OP_VAULT` (source Environment id), `HALLPASS_STORE_ITEM`, `OP_SERVICE_ACCOUNT_TOKEN` (optional).

### feat/grok-elves — `~/hall-pass-live-worktrees/grok-elves`
- **Owns:** `agents/llm.py`, `agents/chief.py`, `agents/gift_elf.py`, `agents/delivery_elf.py`, `tests/test_elves.py`
- **Do:** verify `grok-4.7` tool calling + `response_format: json_object`, tune prompts, and let the gift elf
  choose from the catalog within budget.
- **Done when:** with `XAI_API_KEY` set in real mode, the plan says `planner: grok` and the gift elf buys via
  tool calls. The "no secrets in model messages" test is still green. (Each Grok call bills: get Steven's OK
  before running it.)
- **Contract:** `LLM.complete(messages, tools=None, json_mode=False) -> {"content", "tool_calls":[{"id","name","arguments"}]}`;
  `chief.plan(wishlist, catalog, llm=None) -> {"summary","gifts":[{"item","amount_cents","for"}],"planner"}`;
  `GiftElf(pass_id, tools, llm).buy(item, amount_cents) -> dict`; `DeliveryElf(pass_id, tools).check(order_id) -> dict`.
  Env: `XAI_API_KEY`, `GROK_MODEL`.

### feat/grinch-rotate — `~/hall-pass-live-worktrees/grinch-rotate`
- **Owns:** `hallpass/grinch.py`, `tests/test_grinch.py`
- **Do:** real-mode rotation through `op environment secret edit … -` (stdin). Optional: also rotate
  `TRACKING`, and add a "rotate now" path for a manual panic button.
- **Done when:** in real mode, after Act 3 the source Environment holds a new `CARD`, the old one 401s at
  the store, and the gift elf still buys.
- **Contract:** `GrinchAlarm(passes, op, on_rotate).trigger(pass_id, key) -> {"pass_id","requested_key","revoked":[...],"rotated":[...]}`;
  `.rotate(key) -> [secret names]`. `on_rotate(key, new_value)` registers with the Redactor and re-keys the store.

## Shared (main only, small PRs)
`hallpass/broker.py`, `hallpass/story.py`, `hallpass/receipts.py`, `hallpass/config.py`, `hallpass/events.py`,
`hallpass/redact.py`, `Makefile`, `tests/test_leak.py`, `tests/test_receipts.py`, `tests/conftest.py`,
`scripts/leakcheck.py`, docs.
