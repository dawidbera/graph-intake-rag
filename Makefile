PYTHON := .venv/bin/python
RUFF := .venv/bin/ruff
MYPY := .venv/bin/mypy
PYTEST := .venv/bin/pytest

.PHONY: install lint format typecheck test test-unit test-integration up down logs seed

install:
	python3 -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -e ".[dev]"

lint:
	$(RUFF) check src tests mock_graph
	$(RUFF) format --check src tests mock_graph

format:
	$(RUFF) format src tests mock_graph
	$(RUFF) check --fix src tests mock_graph

typecheck:
	$(MYPY) --strict src

test-unit:
	$(PYTEST) tests/unit -q

test-integration:
	$(PYTEST) tests/integration -q

test:
	$(PYTEST) -q

up:
	docker compose up -d --build

down:
	docker compose down -v

logs:
	docker compose logs -f api mock-msgraph
