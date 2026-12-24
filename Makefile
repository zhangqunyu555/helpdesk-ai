PYTHON ?= python3.11
PY := .venv/bin/python
DESK_CHROME ?= chrome
export DESK_CHROME

.PHONY: setup demo test lint integration browser trace eval evidence verify stack-check stack-browser init up down
setup: .venv/.ready frontend/node_modules/.ready
	npm --prefix frontend run build

.venv/.ready: requirements.txt requirements-dev.txt
	@test -x $(PY) || $(PYTHON) -m venv .venv
	$(PY) -m pip install --disable-pip-version-check -r requirements-dev.txt
	$(PY) -m pip check
	@touch $@

frontend/node_modules/.ready: frontend/package-lock.json frontend/package.json
	npm --prefix frontend ci --no-audit --no-fund
	@touch $@

demo: setup
	$(PY) scripts/local_demo.py

test: .venv/.ready
	$(PY) -m pytest -q --ignore=tests/integration

lint: .venv/.ready frontend/node_modules/.ready
	.venv/bin/ruff check .
	cd frontend && ./node_modules/.bin/prettier --check src scripts vite.config.ts index.html

integration: .venv/.ready
	$(PY) scripts/integration.py --all

browser: setup
	npm --prefix frontend run test:e2e

trace: .venv/.ready
	$(PY) scripts/trace_case.py

eval: .venv/.ready
	$(PY) scripts/quality_gate.py

evidence: .venv/.ready
	$(PY) scripts/recheck_evidence.py

verify: lint integration browser eval evidence

stack-check:
	python3 scripts/stack_check.py

stack-browser: frontend/node_modules/.ready
	python3 scripts/stack_check.py --browser

init:
	python3 scripts/init_env.py

up:
	docker compose build api
	docker compose up -d --no-build --wait --wait-timeout 180

down:
	docker compose down
