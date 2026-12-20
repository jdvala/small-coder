.PHONY: run check test fmt lint

run:
	uv run small-coder --config small-coder.mlx.toml

run-default:
	uv run small-coder

check:
	uv run ruff format --check .
	uv run ruff check .
	uv run ty check
	uv run pytest -v

test:
	uv run pytest -v

fmt:
	uv run ruff format .
	uv run ruff check --fix .

lint:
	uv run ruff check .
	uv run ty check
