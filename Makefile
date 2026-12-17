.PHONY: check
check:
	uv lock --check --offline
	uv run --offline --frozen ruff check .
	uv run --offline --frozen ruff format --check .
	uv run --offline --frozen mypy src
	uv run --offline --frozen pytest -rs
