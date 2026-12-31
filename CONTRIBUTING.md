# Contributing

Thanks for your interest in **claude-rtgit-guard**!

## Design Principles

- **Zero external dependencies.** Everything must run on the **Python 3.9+ standard library** (`fcntl`, `hashlib`, `json`, `difflib`, `argparse`, etc.).
- **POSIX safety first.** All writes to `.rtgit/` must hold `.rtgit/.lock` via `fcntl.flock` and remain safe under concurrent Claude Code sessions.
- **Non-destructive installation.** `install.py` must always preserve existing `settings.json` keys and create a timestamped `.bak-*` backup before modifying it.
- **Deterministic blocking.** Hook conflict messages go to `stderr` with exit code `2` so Claude Code surfaces them directly to the agent.

## Local Development

```sh
# Syntax check
python3 -m py_compile rtgit_hook.py rtgit_cli.py install.py tests/test_rtgit_guard.py

# Run tests
python3 -m unittest discover -s tests -v
```

## Pull Requests

1. Keep changes focused and minimal.
2. Add or update unit/integration tests in `tests/test_rtgit_guard.py`.
3. Confirm CI passes across Ubuntu and macOS.
