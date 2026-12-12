SHELL := /bin/bash
UV ?= $(shell command -v uv 2>/dev/null || echo $(HOME)/.local/bin/uv)
PY311 ?= $(shell command -v python3.11 2>/dev/null || echo $(HOME)/.local/bin/python3.11)
VENV := .venv
PY := $(VENV)/bin/python
PORT ?= 8000
STORE_PORT ?= 8001

.PHONY: venv test demo dev leakcheck live-check replay clean

venv:
	@if [ -x "$(UV)" ]; then \
		$(UV) venv --allow-existing --python 3.11 $(VENV) && $(UV) pip install --python $(PY) -r requirements.txt; \
	else \
		$(PY311) -m venv $(VENV) && $(PY) -m pip install -q -r requirements.txt; \
	fi

test:
	HALLPASS_MODE=mock $(PY) -m pytest -q

demo:
	HALLPASS_MODE=mock $(PY) -m hallpass.story

# Broker + dashboard on :$(PORT), demo store on :$(STORE_PORT). Both share one approval secret per run.
# Ports taken?  make dev PORT=8100 STORE_PORT=8101
dev:
	@export HALLPASS_APPROVAL_SECRET=$${HALLPASS_APPROVAL_SECRET:-$$($(PY) -c 'import secrets;print(secrets.token_hex(32))')}; \
	export STORE_URL=$${STORE_URL:-http://localhost:$(STORE_PORT)} HALLPASS_PORT=$(PORT); \
	$(PY) -m uvicorn store.app:app --host 127.0.0.1 --port $(STORE_PORT) --log-level warning & STORE=$$!; \
	trap "kill $$STORE" EXIT; \
	echo "Dashboard: http://localhost:$(PORT)  (store on :$(STORE_PORT), mode $${HALLPASS_MODE:-mock})"; \
	$(PY) -m hallpass.broker

leakcheck:
	HALLPASS_MODE=mock $(PY) scripts/leakcheck.py

# Real 1Password + Grok, end to end. Needs op signed in (or OP_SERVICE_ACCOUNT_TOKEN) and XAI_API_KEY.
# Step 7 makes one tiny billed Grok call; LIVE_CHECK_SKIP_GROK=1 skips it. Prints no secret values.
live-check:
	HALLPASS_MODE=real $(PY) scripts/live_check.py

replay:
	$(PY) -m hallpass.receipts replay

clean:
	rm -rf $(VENV) .pytest_cache *.db
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
