PYTHON ?= python3
VENV   := .venv
PY     := $(VENV)/bin/python
BIN    := $(VENV)/bin

# jsii warns on every call when the local Node is end-of-life; CI uses Node 22.
export JSII_SILENCE_WARNING_DEPRECATED_NODE_VERSION := 1

.PHONY: setup demo report check-v1 check-v2 test lint fmt seed record infra-setup infra clean

## First run: `make setup` then `make demo`.
setup:
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install --quiet -e '.[dev]'

demo:
	$(BIN)/agentgate demo --quiet

report:
	$(BIN)/agentgate report

check-v1:
	$(BIN)/agentgate check v1

check-v2:
	$(BIN)/agentgate check v2

test:
	$(PY) -m pytest --cov --cov-report=term-missing:skip-covered --cov-fail-under=85

lint:
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .
	$(PY) -m mypy

fmt:
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

seed:
	$(BIN)/agentgate seed

## Re-record model responses (needs AGENTGATE_LLM_API_KEY in .env). Resumes if interrupted.
record:  # a leading '-' because a BLOCKED verdict (exit 1) is a normal outcome here
	-$(BIN)/agentgate check v2 --mode record
	-$(BIN)/agentgate check v1 --mode record

infra-setup:
	$(PY) -m pip install --quiet -r infra/requirements.txt

infra:
	$(PY) -m pytest infra/tests -q
	$(PY) infra/app.py

clean:
	rm -rf data audit report infra/cdk.out .pytest_cache .mypy_cache .ruff_cache .coverage
