"""Self-contained coding tasks for benchmarking small-coder locally."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EvalTask:
    """One isolated coding benchmark task verified with pytest."""

    name: str
    category: str
    prompt: str
    files: dict[str, str]
    test_command: tuple[str, ...] = ("pytest", "-q")


EVAL_TASKS: tuple[EvalTask, ...] = (
    EvalTask(
        name="bugfix_off_by_one",
        category="bugfix",
        prompt=(
            "Fix the pagination bug in `paginator.py` so that `paginate` returns the right "
            "1-indexed page slice and clamps out-of-range pages. Run `pytest -q` to verify."
        ),
        files={
            "paginator.py": (
                "def paginate(items: list[int], page: int, page_size: int) -> list[int]:\n"
                "    if page_size <= 0:\n"
                "        raise ValueError('page_size must be positive')\n"
                "    start = page * page_size\n"
                "    return items[start : start + page_size]\n"
            ),
            "test_paginator.py": (
                "import pytest\n"
                "from paginator import paginate\n\n"
                "def test_paginate_first_and_middle_pages() -> None:\n"
                "    data = [1, 2, 3, 4, 5]\n"
                "    assert paginate(data, 1, 2) == [1, 2]\n"
                "    assert paginate(data, 2, 2) == [3, 4]\n"
                "    assert paginate(data, 3, 2) == [5]\n\n"
                "def test_paginate_bounds() -> None:\n"
                "    assert paginate([1, 2, 3], 0, 2) == [1, 2]\n"
                "    assert paginate([1, 2, 3], 5, 2) == []\n"
                "    with pytest.raises(ValueError):\n"
                "        paginate([1, 2], 1, 0)\n"
            ),
        },
    ),
    EvalTask(
        name="nested_indent_edit",
        category="indentation",
        prompt=(
            "Update `RetryPolicy.next_delay` in `retry.py` so it caps the exponential backoff "
            "at `self.max_delay` instead of growing unboundedly. Run `pytest -q` to verify."
        ),
        files={
            "retry.py": (
                "class RetryPolicy:\n"
                "    def __init__(self, base_delay: float = 0.5, max_delay: float = 5.0) -> None:\n"
                "        self.base_delay = base_delay\n"
                "        self.max_delay = max_delay\n\n"
                "    def next_delay(self, attempt: int) -> float:\n"
                "        if attempt < 0:\n"
                "            raise ValueError('attempt must be >= 0')\n"
                "        return self.base_delay * (2**attempt)\n"
            ),
            "test_retry.py": (
                "import pytest\n"
                "from retry import RetryPolicy\n\n"
                "def test_next_delay_is_capped() -> None:\n"
                "    policy = RetryPolicy(base_delay=1.0, max_delay=4.0)\n"
                "    assert policy.next_delay(0) == 1.0\n"
                "    assert policy.next_delay(1) == 2.0\n"
                "    assert policy.next_delay(2) == 4.0\n"
                "    assert policy.next_delay(5) == 4.0\n\n"
                "def test_negative_attempt_raises() -> None:\n"
                "    with pytest.raises(ValueError):\n"
                "        RetryPolicy().next_delay(-1)\n"
            ),
        },
    ),
    EvalTask(
        name="multi_file_feature",
        category="multi-file",
        prompt=(
            "Add `summarize_by_category(entries)` to `ledger.py` returning a dict of category "
            "totals, and update `report.py` to use it in `format_summary(entries)` sorted "
            "alphabetically as `'category: total'`. Run `pytest -q` to verify."
        ),
        files={
            "ledger.py": (
                "from dataclasses import dataclass\n\n"
                "@dataclass(frozen=True)\n"
                "class Entry:\n"
                "    category: str\n"
                "    amount: float\n"
            ),
            "report.py": (
                "from ledger import Entry\n\n"
                "def format_summary(entries: list[Entry]) -> str:\n"
                "    raise NotImplementedError\n"
            ),
            "test_ledger.py": (
                "from ledger import Entry, summarize_by_category\n"
                "from report import format_summary\n\n"
                "def test_summarize_and_format() -> None:\n"
                "    entries = [\n"
                "        Entry('food', 12.5),\n"
                "        Entry('travel', 30.0),\n"
                "        Entry('food', 7.5),\n"
                "    ]\n"
                "    assert summarize_by_category(entries) == {'food': 20.0, 'travel': 30.0}\n"
                "    assert format_summary(entries) == 'food: 20.00\\ntravel: 30.00'\n"
            ),
        },
    ),
    EvalTask(
        name="json_config_update",
        category="config",
        prompt=(
            "Update `config.json` to set `retries` to 3 and `strict` to true, and update "
            "`loader.py` so `load_config` returns those defaults when keys are omitted. "
            "Run `pytest -q` to verify."
        ),
        files={
            "config.json": '{\n  "timeout": 10,\n  "retries": 1,\n  "strict": false\n}\n',
            "loader.py": (
                "import json\n"
                "from pathlib import Path\n\n"
                "def load_config(path: Path) -> dict[str, object]:\n"
                "    data = json.loads(path.read_text(encoding='utf-8'))\n"
                "    return {\n"
                "        'timeout': data.get('timeout', 10),\n"
                "        'retries': data.get('retries', 1),\n"
                "        'strict': data.get('strict', False),\n"
                "    }\n"
            ),
            "test_loader.py": (
                "import json\n"
                "from pathlib import Path\n"
                "from loader import load_config\n\n"
                "def test_repo_config() -> None:\n"
                "    cfg = load_config(Path('config.json'))\n"
                "    assert cfg == {'timeout': 10, 'retries': 3, 'strict': True}\n\n"
                "def test_defaults_when_omitted(tmp_path: Path) -> None:\n"
                "    p = tmp_path / 'empty.json'\n"
                "    p.write_text(json.dumps({}), encoding='utf-8')\n"
                "    assert load_config(p) == {'timeout': 10, 'retries': 3, 'strict': True}\n"
            ),
        },
    ),
    EvalTask(
        name="fix_failing_edge_cases",
        category="bugfix",
        prompt=(
            "Fix `compute_stats` in `stats.py` so it handles empty sequences (returning None for "
            "min, max, and mean) and ignores `None` entries in the input. Run `pytest -q`."
        ),
        files={
            "stats.py": (
                "def compute_stats(values: list[float | None]) -> dict[str, float | None]:\n"
                "    return {\n"
                "        'min': min(values),\n"
                "        'max': max(values),\n"
                "        'mean': sum(values) / len(values),\n"
                "    }\n"
            ),
            "test_stats.py": (
                "from stats import compute_stats\n\n"
                "def test_empty_and_none_values() -> None:\n"
                "    empty = {'min': None, 'max': None, 'mean': None}\n"
                "    assert compute_stats([]) == empty\n"
                "    assert compute_stats([None, None]) == empty\n"
                "    assert compute_stats([2.0, None, 6.0]) == {\n"
                "        'min': 2.0, 'max': 6.0, 'mean': 4.0\n"
                "    }\n"
            ),
        },
    ),
    EvalTask(
        name="add_strict_parser_flag",
        category="feature",
        prompt=(
            "Add an optional `strict: bool = False` parameter to `parse_pairs` in `parser.py`. "
            "When `strict=True`, raise `ValueError` on malformed items instead of skipping them. "
            "Run `pytest -q` to verify."
        ),
        files={
            "parser.py": (
                "def parse_pairs(raw: str) -> dict[str, str]:\n"
                "    result: dict[str, str] = {}\n"
                "    for token in raw.split(','):\n"
                "        part = token.strip()\n"
                "        if not part or '=' not in part:\n"
                "            continue\n"
                "        key, value = part.split('=', 1)\n"
                "        result[key.strip()] = value.strip()\n"
                "    return result\n"
            ),
            "test_parser.py": (
                "import pytest\n"
                "from parser import parse_pairs\n\n"
                "def test_parse_pairs_lenient_and_strict() -> None:\n"
                "    assert parse_pairs('a=1, bad, b=2') == {'a': '1', 'b': '2'}\n"
                "    assert parse_pairs('a=1, b=2', strict=True) == {'a': '1', 'b': '2'}\n"
                "    with pytest.raises(ValueError):\n"
                "        parse_pairs('a=1, bad', strict=True)\n"
            ),
        },
    ),
)
