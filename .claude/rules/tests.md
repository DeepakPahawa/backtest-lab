---
paths:
  - "backtestlab/tests/**"
---
# Tests

- Synthetic bars only (fixtures in `tests/conftest.py`, `tests/mtf_fixtures.py`, `sdk/testing.py`);
  no network, Kite or real `data_store/`. Use `tmp_path` for DATA_DIR / databases.
- Assert exact numbers you can derive by hand on tiny frames; leave broad regression to goldens.
- For no-lookahead, follow `tests/strategies/test_samples.py`: cut data at a date and assert
  earlier signals don't change.
- Never edit `tests/golden/data/*.json` by hand.
