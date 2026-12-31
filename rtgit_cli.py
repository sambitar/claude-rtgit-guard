#!/usr/bin/env python3
"""Inspect LSN history, audit multi-session collisions, diff, and roll back edits."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import difflib
import json
import os
import sys
from typing import Dict, List, Optional


def _load_log(cwd: str) -> List[Dict]:
    fp = os.path.join(cwd, ".rtgit", "lsn_log.jsonl")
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


def _read_blob(cwd: str, sha: Optional[str]) -> str:
    if not sha:
        return ""
    bp = os.path.join(cwd, ".rtgit", "blobs", sha)
    if not os.path.isfile(bp):
        return ""
    with open(bp, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="rtgit", description="RTGit Guard LSN Time Machine CLI")
    ap.add_argument("--cwd", default=os.getcwd(), help="Project directory containing .rtgit/")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("log", help="List all recorded LSN file edits")
    sub.add_parser("audit", help="Multi-session scorecard, hot shared files, and large shrinks")
    p_diff = sub.add_parser("diff", help="Show unified diff for an LSN")
    p_diff.add_argument("lsn", type=int)
    p_rb = sub.add_parser("rollback", help="Restore the exact BEFORE snapshot for <lsn>")
    p_rb.add_argument("lsn", type=int)
    args = ap.parse_args(argv)

    events = _load_log(args.cwd)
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
        blobs_dir = os.path.join(args.cwd, ".rtgit", "blobs")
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

    target = next((e for e in events if e.get("lsn") == args.lsn), None)
    if not target:
        print(f"LSN #{args.lsn} not found.", file=sys.stderr)
        return 1

    if args.cmd == "diff":
        before = _read_blob(args.cwd, target.get("before_sha"))
        after = _read_blob(args.cwd, target.get("after_sha"))
        print("".join(difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"{target['file']} (before LSN #{args.lsn})",
            tofile=f"{target['file']} (after LSN #{args.lsn})",
        )))
        return 0

    if args.cmd == "rollback":
        fpath = os.path.join(args.cwd, target["file"])
        bsha = target.get("before_sha")
        if bsha is None:
            if os.path.isfile(fpath):
                os.remove(fpath)
            print(f"Rolled back LSN #{args.lsn}: removed newly created {target['file']}")
            return 0
        bpath = os.path.join(args.cwd, ".rtgit", "blobs", bsha)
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
