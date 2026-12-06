# Adapter v0

These conformance primitives are source-checkout-only. See the
[adapter v0 contract](../docs/operations/adapter-v0-contract.md) for the
identity, authorization, and evidence rules.

Run the shared foundation tests from the repository root. No model calls, offline.

```sh
PYTHONDONTWRITEBYTECODE=1 python -m pytest -q adapters/conformance/tests/test_contract.py
```

If the default interpreter lacks pytest, use the existing Python 3.12.13
project environment without installing or syncing dependencies.

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-sync --python 3.12.13 python -m pytest -q adapters/conformance/tests/test_contract.py
```
