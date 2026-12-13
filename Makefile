PYTHON ?= python3
VENV   := .venv
PY     := $(VENV)/bin/python
DB     := data/agentgate.db

.PHONY: setup test lint fmt seed clean

setup:
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install --quiet -e '.[dev]'

test:
	$(PY) -m pytest --cov --cov-report=term-missing:skip-covered

lint:
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .
	$(PY) -m mypy

fmt:
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

seed:
	$(VENV)/bin/agentgate seed --db $(DB)

clean:
	rm -rf data audit .pytest_cache .mypy_cache .ruff_cache .coverage
