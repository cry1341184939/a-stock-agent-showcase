# Context Compression Evidence

Observed on one real workspace context:

- Before: 133,944 characters
- After: 22,637 characters
- Removed: 111,307 characters
- Compression: 83.1%

Scope:

- Character count, not provider-reported tokens.
- One real workspace run, not a production average.
- Raw context is excluded from the public repository.

The implementation and tests are in:

- `agent-workspace/harness/supervisor/context_engineering.py`
- `tests/test_supervisor_context_engineering.py`
