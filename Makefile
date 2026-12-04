# OpenDoc AI — project-level Makefile
# Portable across Linux/macOS. Requires Python 3.11+ and a .venv at ./.venv.
# Recipes use TAB indentation (required by make). Optional tooling is guarded.

SHELL   := /bin/bash
PY      := .venv/bin/python
NPM     := npm
COMPOSE := docker compose
COMPOSE_FILE ?= infra/docker/docker-compose.yml
API_HOST ?= 127.0.0.1
API_PORT ?= 8000
WEB_DIR  := apps/web

export PYTHONPATH := python

.PHONY: help install install-web test lint lint-fix run-api run-worker run-web compose-up compose-down benchmark clean venv

help:
	@echo "OpenDoc AI — available targets:"
	@echo "  install        Create .venv (if missing) and install Python package + dev deps"
	@echo "  install-web    Install Next.js deps under apps/web"
	@echo "  test           Run the full pytest suite"
	@echo "  lint           Run ruff if installed, otherwise echo a no-op message"
	@echo "  lint-fix       Run ruff --fix if installed, otherwise no-op"
	@echo "  run-api        Start FastAPI via uvicorn with reload"
	@echo "  run-worker     Start the background worker loop"
	@echo "  run-web        Start the Next.js dev server (apps/web)"
	@echo "  compose-up     Bring up docker compose services"
	@echo "  compose-down   Tear down docker compose services"
	@echo "  benchmark      Run the benchmark suite when configs exist"
	@echo "  clean          Remove caches, build artefacts and local data (keeps .venv)"
	@echo "  venv           Create .venv with python3 if missing"

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------
venv:
	@test -d .venv || python3 -m venv .venv
	@echo "[venv] ready at ./.venv"

install: venv
	$(PY) -m pip install -U pip setuptools wheel >/dev/null
	$(PY) -m pip install -e ".[dev]"
	@echo "[install] Python package installed (editable + dev extras)"

install-web:
	@if [ -d $(WEB_DIR) ]; then \
	  cd $(WEB_DIR) && $(NPM) install; \
	else \
	  echo "[install-web] $(WEB_DIR) not found — skipping"; \
	fi

# ---------------------------------------------------------------------------
# Quality
# ---------------------------------------------------------------------------
test:
	. .venv/bin/activate && PYTHONPATH=python python -m pytest -q

lint:
	@if $(PY) -c "import ruff" >/dev/null 2>&1; then \
	  $(PY) -m ruff check python tests; \
	else \
	  echo "[lint] ruff not installed — skipping (pip install ruff)"; \
	fi

lint-fix:
	@if $(PY) -c "import ruff" >/dev/null 2>&1; then \
	  $(PY) -m ruff check --fix python tests; \
	else \
	  echo "[lint-fix] ruff not installed — skipping"; \
	fi

# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------
run-api:
	. .venv/bin/activate && PYTHONPATH=python python -m uvicorn \
	  opendoc_ai.api.app:app --host $(API_HOST) --port $(API_PORT) --reload

run-worker:
	. .venv/bin/activate && PYTHONPATH=python python -m opendoc_ai.workers.worker

run-web:
	@if [ -d $(WEB_DIR) ]; then \
	  cd $(WEB_DIR) && $(NPM) run dev; \
	else \
	  echo "[run-web] $(WEB_DIR) not found"; exit 2; \
	fi

# ---------------------------------------------------------------------------
# Compose (graceful when no compose file has been added yet)
# ---------------------------------------------------------------------------
compose-up:
	@if [ -f $(COMPOSE_FILE) ]; then \
	  $(COMPOSE) -f $(COMPOSE_FILE) up -d; \
	else \
	  echo "[compose] $(COMPOSE_FILE) not found — nothing to bring up"; \
	fi

compose-down:
	@if [ -f $(COMPOSE_FILE) ]; then \
	  $(COMPOSE) -f $(COMPOSE_FILE) down; \
	else \
	  echo "[compose] $(COMPOSE_FILE) not found — nothing to tear down"; \
	fi

# ---------------------------------------------------------------------------
# Benchmark / clean
# ---------------------------------------------------------------------------
benchmark:
	@if ls benchmarks/configs/*.y*ml >/dev/null 2>&1; then \
	  . .venv/bin/activate && PYTHONPATH=python:benchmarks python benchmarks/runner.py \
	    --config benchmarks/configs/ocr_vi.yaml \
	    --manifest datasets/samples/manifest.json; \
	else \
	  echo "[benchmark] no benchmark configs yet — nothing to run"; \
	fi

clean:
	rm -rf .pytest_cache
	find python tests -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
	find python -type d -name '*.egg-info' -prune -exec rm -rf {} + 2>/dev/null || true
	rm -rf $(WEB_DIR)/.next $(WEB_DIR)/node_modules
	rm -rf data/objects data/*.db data/*.local.*
	@echo "[clean] caches, builds and local data removed (.venv kept)"
