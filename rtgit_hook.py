#!/usr/bin/env python3
"""Claude Code PreToolUse / PostToolUse RTGit Guard.

Features (zero external dependencies — pure Python stdlib):
  * Atomic `fcntl.flock` locking across concurrent CLI / VS Code tabs & subagents
  * Content-addressed SHA-256 blob storage (`.rtgit/blobs/<sha256>`)
  * Monotonic LSN edit log (`.rtgit/lsn_log.jsonl`)
  * `PreToolUse` collision blocking (exit 2 + stderr message injected into Claude Code)
    when another session modified a file that this session hasn't re-read
  * Shared-file full-`Write` guard (exit 2) forcing surgical `Edit` on files already
    touched by another session
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
READ_TOOLS = {"Read"}


def _rtgit_dir(cwd: str) -> str:
    d = os.path.join(cwd, ".rtgit")
    os.makedirs(os.path.join(d, "blobs"), exist_ok=True)
    return d


def _load_json(fp: str, default: Any) -> Any:
    if not os.path.isfile(fp):
        return default
    try:
        with open(fp, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _save_json(fp: str, obj: Any) -> None:
    tmp = fp + f".tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    os.replace(tmp, fp)


def _store_blob(rdir: str, path: str) -> Optional[str]:
    if not path or not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        data = fh.read()
    sha = hashlib.sha256(data).hexdigest()
    bpath = os.path.join(rdir, "blobs", sha)
    if not os.path.isfile(bpath):
        tmp = bpath + f".tmp.{os.getpid()}"
        with open(tmp, "wb") as out:
            out.write(data)
        os.replace(tmp, bpath)
    return sha


def _load_events(rdir: str) -> List[Dict[str, Any]]:
    log_fp = os.path.join(rdir, "lsn_log.jsonl")
    if not os.path.isfile(log_fp):
        return []
    out: List[Dict[str, Any]] = []
    with open(log_fp, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    return out


def _append_event(rdir: str, events: List[Dict[str, Any]], ev: Dict[str, Any]) -> int:
    lsn = (int(events[-1]["lsn"]) + 1) if events else 1
    ev["lsn"] = lsn
    ev["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(os.path.join(rdir, "lsn_log.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev) + "\n")
    return lsn


def _latest_edit_for(events: List[Dict[str, Any]], rel: str) -> Optional[Dict[str, Any]]:
    for ev in reversed(events):
        if ev.get("file") == rel and ev.get("event") == "edit":
            return ev
    return None


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "post"
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return 0

    tool = str(payload.get("tool_name") or "")
    if tool not in EDIT_TOOLS and tool not in READ_TOOLS:
        return 0

    cwd = str(payload.get("cwd") or os.getcwd())
    tin = payload.get("tool_input") or {}
    fpath = str(tin.get("file_path") or tin.get("notebook_path") or "").strip()
    if not fpath:
        return 0
    if not os.path.isabs(fpath):
        fpath = os.path.abspath(os.path.join(cwd, fpath))
    if f"{os.sep}.rtgit{os.sep}" in fpath:
        return 0

    rdir = _rtgit_dir(cwd)
    rel = os.path.relpath(fpath, cwd)
    sid = str(payload.get("session_id") or "default")

    lock_fp = os.path.join(rdir, ".lock")
    with open(lock_fp, "a+") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            seen_fp = os.path.join(rdir, "seen.json")
            seen = _load_json(seen_fp, {})
            pend_fp = os.path.join(rdir, "pending.json")
            events = _load_events(rdir)
            last_ev = _latest_edit_for(events, rel)

            if tool in READ_TOOLS:
                if last_ev:
                    seen.setdefault(sid, {})[rel] = int(last_ev["lsn"])
                    _save_json(seen_fp, seen)
                return 0

            if mode == "pre":
                if last_ev:
                    owner = str(last_ev.get("session_id") or "")
                    last_lsn = int(last_ev.get("lsn", 0))
                    my_seen = int((seen.get(sid) or {}).get(rel, 0))
                    if owner and owner != sid:
                        if my_seen < last_lsn:
                            sys.stderr.write(
                                f"RTGIT CONFLICT BLOCKED (LSN #{last_lsn}): Another Claude Code session "
                                f"({owner[:8]}) modified '{rel}' after your session last read it. "
                                f"Do NOT overwrite it blindly — either Read '{rel}' first to inspect/merge, "
                                f"or coordinate and work on a different file.\n"
                            )
                            return 2
                        if tool == "Write":
                            sys.stderr.write(
                                f"RTGIT SHARED-FILE GUARD (LSN #{last_lsn}): '{rel}' was also modified by "
                                f"session ({owner[:8]}). Use surgical 'Edit' instead of full-file 'Write' "
                                f"to avoid clobbering their changes.\n"
                            )
                            return 2

                before_sha = _store_blob(rdir, fpath)
                pend = _load_json(pend_fp, {})
                pend[f"{sid}:{rel}"] = {"tool": tool, "before_sha": before_sha, "session_id": sid}
                _save_json(pend_fp, pend)
                return 0

            after_sha = _store_blob(rdir, fpath)
            pend = _load_json(pend_fp, {})
            rec = pend.pop(f"{sid}:{rel}", None)
            _save_json(pend_fp, pend)
            before_sha = rec.get("before_sha") if rec else None

            if before_sha != after_sha:
                new_lsn = _append_event(rdir, events, {
                    "event": "edit",
                    "tool": tool,
                    "file": rel,
                    "before_sha": before_sha,
                    "after_sha": after_sha,
                    "session_id": sid,
                })
                seen.setdefault(sid, {})[rel] = new_lsn
                _save_json(seen_fp, seen)
            return 0
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


if __name__ == "__main__":
    sys.exit(main())
