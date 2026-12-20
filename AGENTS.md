# small-coder

Repo rules for coding agents working in this repository:

- Keep Python flat, typed, and simple (max 3 nesting levels, avoid over-abstraction).
- Preserve the strict 4-tool invariant (`read_file`, `write_file`, `edit_file`, `run_command`) unless `plugins.allow_extra_tools` is enabled.
- Run checks before committing:
  - `uv run ruff format --check .`
  - `uv run ruff check .`
  - `uv run ty check`
  - `uv run pytest -v`
