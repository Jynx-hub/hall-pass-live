# AGENTS.md: house rules for humans and coding agents

1. **Never print, log or write a secret value.** That covers stdout, logs, receipts, events, exceptions,
   test output and commit messages. Names, pass ids and HTTP status codes are fine.
2. **Env vars only.** Configuration comes from the environment (names in `hallpass/config.py`).
   **Do not create `.env` files.** `.gitignore` blocks `.env*` anyway.
3. **Secrets are never sent to the model.** Elves get pass ids and redacted tool results. All LLM calls go
   through `agents/llm.py::GuardedLLM`. Don't bypass it.
4. **Only fake keys in the repo.** The `FAKE_*` constants in `hallpass/config.py` are the only secrets
   allowed in git. Real values live in 1Password.
5. **Values over stdin, never argv.** `op ... secret create|edit <NAME> - --environment <id>` with JSON on
   stdin. Never `--value`, never `field=value` on the command line. Other processes can read argv.
6. **Errors don't echo `op` output.** `RealOpClient` raises with the command name and exit code only.
7. **New outbound channels get scrubbed.** If you add an event, receipt field or tool result, make sure it
   flows through `Redactor`/`EventBus`/`Receipts`, then run `make leakcheck`.
8. **No `git push`, no new GitHub repos, without Steven's OK.**
9. **Stay in your owned files** (see `TASKS.md`). Shared files (`broker.py`, `story.py`, `receipts.py`,
   `config.py`, `events.py`, `redact.py`, `Makefile`, `tests/test_leak.py`, `tests/conftest.py`) change
   only through small PRs to `main`.
10. **Green before merge:** `make test && make demo && make leakcheck`.
