#!/usr/bin/env python3
"""Inspect LSN history, audit multi-session collisions, diff, roll back edits, and prune blobs."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import difflib
import json
import os
import sys
import time
from typing import Dict, List, Optional, Set


def _find_repo_root(start: str) -> str:
    cur = os.path.abspath(start)
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return os.path.abspath(start)
        cur = parent


def _load_log(root: str) -> List[Dict]:
    fp = os.path.join(root, ".rtgit", "lsn_log.jsonl")
    if not os.path.isfile(fp):
        return []
    out: List[Dict] = []
    with open(fp, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    return out


def _read_blob(root: str, sha: Optional[str]) -> str:
    if not sha:
        return ""
    bp = os.path.join(root, ".rtgit", "blobs", sha)
    if not os.path.isfile(bp):
        return ""
    with open(bp, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _pending_shas(root: str) -> Set[str]:
    fp = os.path.join(root, ".rtgit", "pending.json")
    if not os.path.isfile(fp):
        return set()
    try:
        with open(fp, encoding="utf-8") as fh:
            pend = json.load(fh)
    except Exception:
        return set()
    shas: Set[str] = set()
    if isinstance(pend, dict):
        for rec in pend.values():
            if not isinstance(rec, dict):
                continue
            bsha = rec.get("before_sha")
            if isinstance(bsha, str) and bsha:
                shas.add(bsha)
            dirty = rec.get("dirty")
            if isinstance(dirty, dict):
                for sha in dirty.values():
                    if isinstance(sha, str) and sha:
                        shas.add(sha)
    return shas


def _event_epoch(ev: Dict) -> Optional[float]:
    ts = ev.get("ts")
    if not isinstance(ts, str):
        return None
    try:
        return time.mktime(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    except Exception:
        return None


def _cmd_prune(
    root: str,
    events: List[Dict],
    keep_days: Optional[int],
    keep_last: Optional[int],
    dry_run: bool,
) -> int:
    blobs_dir = os.path.join(root, ".rtgit", "blobs")
    if not os.path.isdir(blobs_dir):
        print("No blobs directory found.")
        return 0

    keep_shas: Set[str] = _pending_shas(root)

    if keep_days is None and keep_last is None:
        for e in events:
            for k in ("before_sha", "after_sha"):
                s = e.get(k)
                if isinstance(s, str) and s:
                    keep_shas.add(s)
    else:
        cutoff = (time.time() - keep_days * 86400) if keep_days is not None else None
        per_file: Dict[str, List[Dict]] = defaultdict(list)
        for e in events:
            f = e.get("file")
            if f:
                per_file[f].append(e)
            if cutoff is not None:
                ep = _event_epoch(e)
                if ep is None or ep >= cutoff:
                    for k in ("before_sha", "after_sha"):
                        s = e.get(k)
                        if isinstance(s, str) and s:
                            keep_shas.add(s)
        if keep_last is not None and keep_last > 0:
            for evs in per_file.values():
                for e in evs[-keep_last:]:
                    for k in ("before_sha", "after_sha"):
                        s = e.get(k)
                        if isinstance(s, str) and s:
                            keep_shas.add(s)

    removed_count = 0
    removed_bytes = 0
    kept_count = 0
    for name in sorted(os.listdir(blobs_dir)):
        bp = os.path.join(blobs_dir, name)
        if not os.path.isfile(bp):
            continue
        if name in keep_shas:
            kept_count += 1
            continue
        try:
            size = os.path.getsize(bp)
        except OSError:
            size = 0
        if not dry_run:
            try:
                os.remove(bp)
            except OSError:
                continue
        removed_count += 1
        removed_bytes += size

    verb = "Would prune" if dry_run else "Pruned"
    print(f"{verb} {removed_count} blob(s) ({removed_bytes:,} bytes); kept {kept_count} blob(s).")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="rtgit", description="RTGit Guard LSN Time Machine CLI")
    ap.add_argument("--cwd", default=os.getcwd(), help="Project directory (walks up to .git root)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("log", help="List all recorded LSN file edits")
    sub.add_parser("audit", help="Multi-session scorecard, hot shared files, and large shrinks")
    p_diff = sub.add_parser("diff", help="Show unified diff for an LSN")
    p_diff.add_argument("lsn", type=int)
    p_rb = sub.add_parser("rollback", help="Restore the exact BEFORE snapshot for <lsn>")
    p_rb.add_argument("lsn", type=int)
    p_pr = sub.add_parser("prune", help="Remove unreferenced or old blobs from .rtgit/blobs")
    p_pr.add_argument("--keep-days", type=int, default=None, help="Keep blobs referenced by events newer than N days")
    p_pr.add_argument("--keep-last", type=int, default=None, help="Keep blobs for the last N edits of each file")
    p_pr.add_argument("--dry-run", action="store_true", help="Report what would be pruned without deleting")
    args = ap.parse_args(argv)

    root = _find_repo_root(args.cwd)
    events = _load_log(root)
    if args.cmd == "log":
        if not events:
            print("No LSN edits recorded yet.")
            return 0
        for e in events:
            b = (e.get("before_sha") or "NEW")[:8]
            a = (e.get("after_sha") or "DEL")[:8]
            sid = (e.get("session_id") or "?")[:8]
            print(f"LSN #{e['lsn']:<3} {e['ts']}  sess={sid:<8} {e['tool']:<9} {e['file']}  ({b} -> {a})")
        return 0

    if args.cmd == "audit":
        if not events:
            print("No LSN edits recorded yet.")
            return 0
        by_sess = Counter((e.get("session_id") or "?")[:8] for e in events)
        file_sess = defaultdict(set)
        shrinks = []
        blobs_dir = os.path.join(root, ".rtgit", "blobs")
        for e in events:
            file_sess[e["file"]].add((e.get("session_id") or "?")[:8])
            bsha, asha = e.get("before_sha"), e.get("after_sha")
            bs = os.path.getsize(os.path.join(blobs_dir, bsha)) if bsha and os.path.isfile(os.path.join(blobs_dir, bsha)) else 0
            a_s = os.path.getsize(os.path.join(blobs_dir, asha)) if asha and os.path.isfile(os.path.join(blobs_dir, asha)) else 0
            if bsha and (a_s - bs) <= -500:
                shrinks.append((e["lsn"], e["file"], bs, a_s, a_s - bs, (e.get("session_id") or "?")[:8]))
        hot = sorted(((f, sorted(s)) for f, s in file_sess.items() if len(s) >= 2), key=lambda x: (-len(x[1]), x[0]))
        print(f"RTGit Audit: {len(events)} edits | {len(file_sess)} files | {len(by_sess)} sessions")
        print("Sessions:", ", ".join(f"{k}={v}" for k, v in by_sess.most_common()))
        print(f"Hot shared files ({len(hot)}):")
        for f, sids in hot[:15]:
            print(f"  - {f}  ({len(sids)} sessions: {', '.join(sids)})")
        print(f"Large shrinks >= 500B ({len(shrinks)}):")
        for lsn, f, bs, a_s, delta, sid in shrinks[:15]:
            print(f"  - LSN #{lsn:<3} {f}  {bs}B -> {a_s}B ({delta:+d}B)  sess={sid}")
        return 0

    if args.cmd == "prune":
        return _cmd_prune(root, events, args.keep_days, args.keep_last, args.dry_run)

    target = next((e for e in events if e.get("lsn") == args.lsn), None)
    if not target:
        print(f"LSN #{args.lsn} not found.", file=sys.stderr)
        return 1

    if args.cmd == "diff":
        before = _read_blob(root, target.get("before_sha"))
        after = _read_blob(root, target.get("after_sha"))
        print("".join(difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"{target['file']} (before LSN #{args.lsn})",
            tofile=f"{target['file']} (after LSN #{args.lsn})",
        )))
        return 0

    if args.cmd == "rollback":
        fpath = os.path.join(root, target["file"])
        bsha = target.get("before_sha")
        if bsha is None:
            if os.path.isfile(fpath):
                os.remove(fpath)
            print(f"Rolled back LSN #{args.lsn}: removed newly created {target['file']}")
            return 0
        bpath = os.path.join(root, ".rtgit", "blobs", bsha)
        if not os.path.isfile(bpath):
            print(f"Missing blob {bsha}", file=sys.stderr)
            return 1
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(bpath, "rb") as src, open(fpath, "wb") as dst:
            dst.write(src.read())
        print(f"Rolled back LSN #{args.lsn}: restored {target['file']} to exact BEFORE state ({bsha[:8]})")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
