#!/usr/bin/env python3
"""Claude Code PreToolUse / PostToolUse RTGit Guard.

Features (zero external dependencies — pure Python stdlib):
  * Atomic `fcntl.flock` locking across concurrent CLI / VS Code tabs & subagents
  * Git repo-root discovery (walks up to `.git`, falls back to `cwd`)
  * Content-addressed SHA-256 blob storage (`.rtgit/blobs/<sha256>`)
  * Monotonic LSN edit log (`.rtgit/lsn_log.jsonl`)
  * `PreToolUse` collision blocking (exit 2 + stderr message injected into Claude Code)
    when another session modified a file that this session hasn't re-read
  * Shared-file full-`Write` guard (exit 2) forcing surgical `Edit` on files already
    touched by another session
  * Post-`Bash` git status/diff tracking to capture shell edits (`sed -i`, heredocs,
    formatters, `git checkout`)
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
READ_TOOLS = {"Read"}
BASH_TOOLS = {"Bash"}
MAX_BASH_BLOB_BYTES = 5 * 1024 * 1024  # 5 MiB cap for automatic Bash snapshots


def _find_repo_root(start: str) -> str:
    cur = os.path.abspath(start)
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return os.path.abspath(start)
        cur = parent


def _rtgit_dir(root: str) -> str:
    d = os.path.join(root, ".rtgit")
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


def _store_bytes_blob(rdir: str, data: bytes) -> str:
    sha = hashlib.sha256(data).hexdigest()
    bpath = os.path.join(rdir, "blobs", sha)
    if not os.path.isfile(bpath):
        tmp = bpath + f".tmp.{os.getpid()}"
        with open(tmp, "wb") as out:
            out.write(data)
        os.replace(tmp, bpath)
    return sha


def _store_blob(rdir: str, path: str, max_bytes: Optional[int] = None) -> Optional[str]:
    if not path or not os.path.isfile(path):
        return None
    if max_bytes is not None:
        try:
            if os.path.getsize(path) > max_bytes:
                return None
        except OSError:
            return None
    with open(path, "rb") as fh:
        data = fh.read()
    return _store_bytes_blob(rdir, data)


def _git_bytes(root: str, *args: str) -> Optional[bytes]:
    try:
        res = subprocess.run(
            ["git", "-C", root, *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except Exception:
        return None
    if res.returncode != 0:
        return None
    return res.stdout


def _git_head(root: str) -> Optional[str]:
    out = _git_bytes(root, "rev-parse", "HEAD")
    return out.decode("utf-8", errors="replace").strip() if out else None


def _git_dirty_files(root: str) -> Optional[List[str]]:
    out = _git_bytes(root, "status", "--porcelain=v1", "-z")
    if out is None:
        return None
    tokens = out.decode("utf-8", errors="replace").split("\0")
    rels: List[str] = []
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4:
            continue
        status = entry[:2]
        path = entry[3:]
        if path and not path.startswith(f".rtgit{os.sep}") and path != ".rtgit":
            rels.append(path)
        if ("R" in status or "C" in status) and i < len(tokens):
            old_path = tokens[i]
            i += 1
            if old_path and not old_path.startswith(f".rtgit{os.sep}") and old_path != ".rtgit":
                rels.append(old_path)
    return sorted(set(rels))


def _store_git_head_blob(rdir: str, root: str, rel: str) -> Optional[str]:
    data = _git_bytes(root, "show", f"HEAD:{rel}")
    if data is None or len(data) > MAX_BASH_BLOB_BYTES:
        return None
    return _store_bytes_blob(rdir, data)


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
    events.append(ev)
    return lsn


def _latest_edit_for(events: List[Dict[str, Any]], rel: str) -> Optional[Dict[str, Any]]:
    for ev in reversed(events):
        if ev.get("file") == rel and ev.get("event") == "edit":
            return ev
    return None


def _handle_bash(mode: str, rdir: str, root: str, sid: str) -> int:
    if not os.path.exists(os.path.join(root, ".git")):
        return 0
    pend_fp = os.path.join(rdir, "pending.json")
    seen_fp = os.path.join(rdir, "seen.json")
    pend_key = f"bash:{sid}"

    if mode == "pre":
        dirty_list = _git_dirty_files(root)
        if dirty_list is None:
            return 0
        head = _git_head(root)
        dirty_map: Dict[str, Optional[str]] = {}
        for rel in dirty_list:
            full = os.path.join(root, rel)
            dirty_map[rel] = _store_blob(rdir, full, max_bytes=MAX_BASH_BLOB_BYTES)
        pend = _load_json(pend_fp, {})
        pend[pend_key] = {"tool": "Bash", "head": head, "dirty": dirty_map, "session_id": sid}
        _save_json(pend_fp, pend)
        return 0

    pend = _load_json(pend_fp, {})
    rec = pend.pop(pend_key, None)
    _save_json(pend_fp, pend)
    if not rec:
        return 0

    post_head = _git_head(root)
    if post_head != rec.get("head"):
        return 0

    after_list = _git_dirty_files(root)
    if after_list is None:
        return 0

    pre_dirty: Dict[str, Optional[str]] = rec.get("dirty") or {}
    after_dirty: Dict[str, Optional[str]] = {}
    for rel in after_list:
        full = os.path.join(root, rel)
        after_dirty[rel] = _store_blob(rdir, full, max_bytes=MAX_BASH_BLOB_BYTES)

    candidates = sorted(set(pre_dirty) | set(after_dirty))
    if not candidates:
        return 0

    events = _load_events(rdir)
    seen = _load_json(seen_fp, {})
    seen_changed = False
    head_cache: Dict[str, Optional[str]] = {}

    def _head_blob(rel_path: str) -> Optional[str]:
        if rel_path not in head_cache:
            head_cache[rel_path] = _store_git_head_blob(rdir, root, rel_path)
        return head_cache[rel_path]

    for rel in candidates:
        before_sha = pre_dirty[rel] if rel in pre_dirty else _head_blob(rel)
        after_sha = after_dirty[rel] if rel in after_dirty else _head_blob(rel)
        if before_sha != after_sha:
            new_lsn = _append_event(rdir, events, {
                "event": "edit",
                "tool": "Bash",
                "file": rel,
                "before_sha": before_sha,
                "after_sha": after_sha,
                "session_id": sid,
            })
            seen.setdefault(sid, {})[rel] = new_lsn
            seen_changed = True

    if seen_changed:
        _save_json(seen_fp, seen)
    return 0


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "post"
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return 0

    tool = str(payload.get("tool_name") or "")
    if tool not in EDIT_TOOLS and tool not in READ_TOOLS and tool not in BASH_TOOLS:
        return 0

    cwd = str(payload.get("cwd") or os.getcwd())
    root = _find_repo_root(cwd)
    rdir = _rtgit_dir(root)
    sid = str(payload.get("session_id") or "default")

    if tool in BASH_TOOLS:
        lock_fp = os.path.join(rdir, ".lock")
        with open(lock_fp, "a+") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                return _handle_bash(mode, rdir, root, sid)
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    tin = payload.get("tool_input") or {}
    fpath = str(tin.get("file_path") or tin.get("notebook_path") or "").strip()
    if not fpath:
        return 0
    if not os.path.isabs(fpath):
        fpath = os.path.abspath(os.path.join(cwd, fpath))
    if f"{os.sep}.rtgit{os.sep}" in fpath:
        return 0

    rel = os.path.relpath(fpath, root)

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
