#!/usr/bin/env python3
"""Safe installer/uninstaller for claude-rtgit-guard (merges into settings.json cleanly)."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK_SCRIPT = os.path.join(HERE, "rtgit_hook.py")
MARKER = "rtgit_hook.py"


def _settings_path(global_mode: bool, project: str) -> str:
    if global_mode:
        return os.path.expanduser("~/.claude/settings.json")
    return os.path.join(os.path.abspath(project), ".claude", "settings.json")


def _load(fp: str) -> dict:
    if not os.path.isfile(fp):
        return {}
    with open(fp, encoding="utf-8") as fh:
        return json.load(fh)


def _save_with_backup(fp: str, obj: dict) -> None:
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    if os.path.isfile(fp):
        bak = f"{fp}.bak-{int(time.time())}"
        shutil.copy2(fp, bak)
    with open(fp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2)
        fh.write("\n")


def _strip_existing(hooks: dict) -> dict:
    cleaned = {}
    for ev_name, entries in (hooks or {}).items():
        kept = []
        for entry in entries or []:
            sub = [h for h in (entry.get("hooks") or []) if MARKER not in str(h.get("command", ""))]
            if sub:
                kept.append({**entry, "hooks": sub})
        if kept:
            cleaned[ev_name] = kept
    return cleaned


def main() -> int:
    ap = argparse.ArgumentParser(description="Install or uninstall claude-rtgit-guard hooks safely.")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--project", help="Install/uninstall inside <project>/.claude/settings.json")
    mode.add_argument("--global", dest="global_mode", action="store_true", help="Install/uninstall in ~/.claude/settings.json")
    ap.add_argument("--uninstall", action="store_true", help="Remove rtgit_hook.py entries cleanly")
    args = ap.parse_args()

    fp = _settings_path(args.global_mode, args.project or "")
    data = _load(fp)
    hooks = _strip_existing(data.get("hooks") or {})

    if args.uninstall:
        if hooks:
            data["hooks"] = hooks
        else:
            data.pop("hooks", None)
        _save_with_backup(fp, data)
        print(f"Uninstalled claude-rtgit-guard from {fp}")
        return 0

    pre_entry = {
        "matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash",
        "hooks": [{"type": "command", "command": f"python3 {HOOK_SCRIPT} pre"}],
    }
    post_entry = {
        "matcher": "Read|Edit|Write|MultiEdit|NotebookEdit|Bash",
        "hooks": [{"type": "command", "command": f"python3 {HOOK_SCRIPT} post"}],
    }
    hooks.setdefault("PreToolUse", []).append(pre_entry)
    hooks.setdefault("PostToolUse", []).append(post_entry)
    data["hooks"] = hooks
    _save_with_backup(fp, data)
    print(f"Installed claude-rtgit-guard into {fp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
