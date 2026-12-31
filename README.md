<div align="center">

# claude-rtgit-guard

**Zero-dependency LSN Time Machine & multi-session collision guard for Claude Code (CLI & VS Code).**

[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![Dependencies: Zero](https://img.shields.io/badge/dependencies-zero-brightgreen.svg)](#requirements)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
[![Platform: macOS | Linux](https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey.svg)](#requirements)

Stop concurrent Claude Code tabs, CLI runs, and subagents from silently overwriting each other's files.

</div>

---

## Why

When you run multiple Claude Code sessions in the same repository, they **will** clobber each other's edits. Telling agents *"coordinate before editing"* in a prompt does not work reliably — models forget under context pressure.

`claude-rtgit-guard` enforces coordination **structurally inside the harness** using Claude Code's `PreToolUse` and `PostToolUse` hooks:

| Problem | Prompt-only | `claude-rtgit-guard` |
| --- | --- | --- |
| Session B blindly overwrites Session A's edit | Silent data loss | **Blocked (`exit 2`)** until Session B runs `Read` |
| Agent replaces an entire shared file with `Write` | Drops other session's lines | **Blocked (`exit 2`)** — steered to surgical `Edit` |
| "Who changed `auth.ts` 10 minutes ago?" | Guesswork / `git diff` | Monotonic **LSN journal** with session ID & SHA-256 |
| Recovering from a bad agent edit | Manual undo / lost untracked file | **`rtgit_cli.py rollback <lsn>`** exact byte restore |
| Setup cost | None | **1 command**, zero pip packages, no daemon |

---

## How It Works

```mermaid
flowchart TD
    A["Claude Code Session<br/>(Tab 1 / Tab 2 / CLI / Subagent)"] --> P["PreToolUse Hook<br/>Edit | Write | MultiEdit | NotebookEdit"]
    A --> Q["PostToolUse Hook<br/>Read | Edit | Write | MultiEdit | NotebookEdit"]

    P --> L["fcntl.flock(.rtgit/.lock)"]
    L --> C{"Another session wrote<br/>a newer LSN?"}
    C -- Yes --> B1["exit 2 — RTGIT CONFLICT BLOCKED<br/>Tell Claude to Read first"]
    C -- No --> W{"Full-file Write on<br/>a shared file?"}
    W -- Yes --> B2["exit 2 — RTGIT SHARED-FILE GUARD<br/>Steer Claude to Edit"]
    W -- No --> S1["Save BEFORE blob<br/>.rtgit/blobs/&lt;sha256&gt;"]

    Q --> R{"Tool == Read?"}
    R -- Yes --> U["Update .rtgit/seen.json<br/>unlock latest LSN for session"]
    R -- No --> S2["Save AFTER blob &amp; append<br/>monotonic LSN to lsn_log.jsonl"]
```

---

## Features

- **Atomic LSN Journal (`.rtgit/lsn_log.jsonl`)** — serialized with POSIX `fcntl.flock` so concurrent sessions never corrupt history.
- **Content-Addressed Snapshots (`.rtgit/blobs/<sha256>`)** — exact `BEFORE` and `AFTER` bytes saved for every `Edit`, `Write`, `MultiEdit`, and `NotebookEdit`.
- **Blind-Overwrite Blocking (`exit 2`)** — blocks edits when another session modified the target file after this session last read it, returning a clear conflict message straight to Claude Code.
- **`Read`-to-Unlock** — reading a file records its latest LSN in `.rtgit/seen.json`, allowing intentional merges to proceed.
- **Shared-File Full-`Write` Guard** — blocks full-file `Write` on shared files even after reading, guiding the agent to surgical `Edit`.
- **Time Machine CLI (`rtgit_cli.py`)** — inspect history (`log`), spot contention & big deletions (`audit`), view unified diffs (`diff <lsn>`), restore exact prior bytes (`rollback <lsn>`), and clean up old/unreferenced blobs (`prune`).
- **Git Repo-Root Scoping** — walks up to `.git` (falling back to `cwd`), so sessions started in subfolders share one `.rtgit/` state and consistent repo-relative paths.
- **Bash Edit Tracking** — snapshots dirty/untracked files around `Bash` calls via `git status`/`git show HEAD:<path>` (capped at 5 MiB per file) so shell edits (`sed -i`, heredocs, formatters, `git checkout`) are logged and guarded too.
- **Zero Dependencies** — pure Python 3.9+ standard library. No daemon, no database server, no network calls.

---

## Requirements

- **Python 3.9+** (standard library only)
- **macOS / Linux** (POSIX `fcntl.flock`)
- **Claude Code** (CLI or VS Code extension)

---

## Quick Start

### Install for a single repository (recommended)

```sh
git clone https://github.com/sambitar/claude-rtgit-guard.git
cd claude-rtgit-guard
python3 install.py --project /path/to/your/repo
```

### Or install globally (all Claude Code CLI & VS Code sessions)

```sh
python3 install.py --global
```

> `install.py` **safely merges** into `settings.json` and creates a timestamped `.bak-*` backup. Existing environment variables, permissions, and other hooks are preserved.

### Uninstall cleanly

```sh
python3 install.py --project /path/to/your/repo --uninstall
# or
python3 install.py --global --uninstall
```

---

## CLI Reference

```sh
# List every recorded LSN edit (timestamp, session, tool, file, sha256)
python3 rtgit_cli.py --cwd /path/to/repo log

# Multi-session scorecard, hot shared files, and large shrinks (>= 500 B)
python3 rtgit_cli.py --cwd /path/to/repo audit

# Inspect exact unified diff for LSN #42
python3 rtgit_cli.py --cwd /path/to/repo diff 42

# Roll back LSN #42 to its exact BEFORE snapshot (or remove newly created files)
python3 rtgit_cli.py --cwd /path/to/repo rollback 42

# Prune orphan blobs (or limit retained history with --keep-days / --keep-last)
python3 rtgit_cli.py --cwd /path/to/repo prune --dry-run
python3 rtgit_cli.py --cwd /path/to/repo prune --keep-days 14 --keep-last 10
```

### What Claude sees on a conflict (`exit 2`)

```text
RTGIT CONFLICT BLOCKED (LSN #1): app.py was modified by another session
since you last read it. Run Read on app.py first to inspect the latest
version before editing.
```

---

## Real-World Stress Test

Validated live against **6 concurrent VS Code Claude Code sessions** working in the same TypeScript monorepo:

| Metric | Result |
| --- | --- |
| LSN edits captured | **216** |
| Unique files tracked | **120** |
| Corrupted log lines (`fcntl.flock`) | **0** |
| Hot shared files surfaced by `audit` | **18** |
| Large negative byte deltas (`>= 500 B`) flagged | **9** |

---

## Local Storage Layout (`.rtgit/`)

Add `.rtgit/` to your project's `.gitignore` (it contains local session state and snapshots):

```text
.rtgit/
├── .lock             # POSIX flock mutex for concurrent hook calls
├── lsn_log.jsonl     # Append-only monotonic edit journal
├── seen.json         # Per-session last-read / last-written LSN map
├── pending.json      # In-flight PreToolUse -> PostToolUse metadata
└── blobs/
    └── <sha256>      # Content-addressed BEFORE / AFTER file snapshots
```

---

## Limitations & Scope

- **Single-machine by design.** State lives locally in `.rtgit/`; cross-machine sync is intentionally out of scope so installation stays zero-dependency.
- **POSIX only.** Uses `fcntl.flock` (macOS and Linux).
- **Hook-based.** Protects tools routed through Claude Code's `PreToolUse` / `PostToolUse` hooks (`Read`, `Edit`, `Write`, `MultiEdit`, `NotebookEdit`, and `Bash` inside git repos). `Bash` tracking detects working-tree changes when `HEAD` does not move (commits/branch switches are skipped) and caps automatic snapshots at 5 MiB per file.

---

## Development & Tests

```sh
python3 -m unittest discover -s tests -v
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

---

## License

[MIT](LICENSE)
