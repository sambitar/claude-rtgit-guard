# claude-rtgit-guard

**Zero-dependency LSN Time Machine & multi-session collision guard for Claude Code (CLI & VS Code).**

When you run multiple Claude Code tabs, CLI sessions, or subagents in the same repository, they **will** silently overwrite each other's files. Prompts alone cannot stop it — Claude doesn't reliably remember to check locks or coordinate.

`claude-rtgit-guard` enforces safety **structurally inside the harness** via Claude Code's `PreToolUse` / `PostToolUse` hooks — no background daemon, no database server, no third-party dependencies.

---

## What It Does

- **Atomic LSN Journal (`.rtgit/lsn_log.jsonl`)** — protected with `fcntl.flock` so concurrent sessions never corrupt history.
- **Content-Addressed Snapshots (`.rtgit/blobs/<sha256>`)** — exact BEFORE & AFTER bytes saved for every `Edit`, `Write`, `MultiEdit`, and `NotebookEdit`.
- **Blind-Overwrite Blocking (`exit 2`)** — if Session A modified `file.ts` after Session B last read it, Session B's write is **blocked** with an explicit conflict message injected straight into Claude Code.
- **`Read`-to-Unlock** — reading a file refreshes that session's `seen.json` LSN so intentional merges proceed cleanly.
- **Shared-File Full-`Write` Guard** — even *after* reading a shared file, full-file `Write` is blocked (`exit 2`), steering the agent to surgical `Edit` instead.
- **Instant Time Machine CLI (`rtgit_cli.py`)** — `log`, `audit`, `diff <lsn>`, and `rollback <lsn>` (restores exact prior bytes or removes newly created files).

---

## Architecture

```text
Claude Code (Tab 1 / Tab 2 / CLI / Subagents)
       │
       ├── PreToolUse (Edit | Write | MultiEdit | NotebookEdit)
       │       ├── fcntl.flock(.rtgit/.lock)
       │       ├── Blind overwrite by another session? ──► exit 2 (BLOCKED)
       │       ├── Full-file Write on shared file?     ──► exit 2 (Use Edit)
       │       └── Save BEFORE blob -> .rtgit/blobs/<sha256>
       │
       └── PostToolUse (Read | Edit | Write | MultiEdit | NotebookEdit)
               ├── Read  ──► update .rtgit/seen.json[session][file] = latest_lsn
               └── Edit  ──► save AFTER blob + append monotonic LSN to lsn_log.jsonl
```

---

## Requirements

- **Python 3.9+** (standard library only — **zero pip dependencies**)
- **macOS / Linux** (uses POSIX `fcntl.flock`)
- **Claude Code** (CLI or VS Code extension)

---

## Quick Start (30 Seconds)

### Install for one project (recommended)
```sh
python3 install.py --project /path/to/your/repo
```

### Or install globally (all Claude Code CLI + VS Code sessions)
```sh
python3 install.py --global
```

`install.py` **safely merges** into `settings.json` and creates a timestamped `.bak-*` backup — it never wipes your existing env vars, permissions, or other hooks.

### Uninstall cleanly
```sh
python3 install.py --project /path/to/your/repo --uninstall
# or
python3 install.py --global --uninstall
```

---

## CLI Reference

```sh
# List every recorded LSN edit (timestamp, session ID, tool, file, sha256)
python3 rtgit_cli.py --cwd /path/to/repo log

# Multi-session scorecard, hot shared files, and large shrinks (>= 500 B)
python3 rtgit_cli.py --cwd /path/to/repo audit

# Inspect exact unified diff for LSN #42
python3 rtgit_cli.py --cwd /path/to/repo diff 42

# Roll back LSN #42 to its exact BEFORE snapshot
python3 rtgit_cli.py --cwd /path/to/repo rollback 42
```

---

## Real-World Stress Test

Tested live against **6 concurrent VS Code Claude Code sessions** building a full TypeScript monorepo:

- **`216` LSN edits** captured across **`120` unique files**
- **`0` corrupted log lines** under concurrent `fcntl.flock` writes
- **`18` hot shared files** identified automatically by `rtgit_cli.py audit`
- **`9` large negative byte deltas (`>= 500 B`)** surfaced instantly for review

---

## Run Tests

```sh
python3 -m unittest discover -s tests -v
```

---

## License

MIT — see [LICENSE](LICENSE).
