#!/usr/bin/env python3
"""Unit & integration tests for claude-rtgit-guard (zero external dependencies)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "rtgit_hook.py")
CLI = os.path.join(ROOT, "rtgit_cli.py")
INSTALL = os.path.join(ROOT, "install.py")


def _hook(mode: str, cwd: str, tool: str, sid: str, fpath: str):
    payload = json.dumps({
        "tool_name": tool,
        "cwd": cwd,
        "session_id": sid,
        "tool_input": {"file_path": fpath},
    })
    return subprocess.run([sys.executable, HOOK, mode], input=payload, text=True, capture_output=True)


class TestRtGitGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_collision_block_read_unlock_write_guard_and_edit_allow(self):
        fp = os.path.join(self.cwd, "app.py")
        # 1. Session A creates app.py (LSN #1)
        self.assertEqual(_hook("pre", self.cwd, "Write", "sess_AAA", fp).returncode, 0)
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write("print('v1')\n")
        self.assertEqual(_hook("post", self.cwd, "Write", "sess_AAA", fp).returncode, 0)

        # 2. Session B tries blind Edit -> BLOCKED (exit 2)
        blk = _hook("pre", self.cwd, "Edit", "sess_BBB", fp)
        self.assertEqual(blk.returncode, 2)
        self.assertIn("RTGIT CONFLICT BLOCKED (LSN #1)", blk.stderr)

        # 3. Session B Reads app.py -> unlocks LSN #1
        self.assertEqual(_hook("post", self.cwd, "Read", "sess_BBB", fp).returncode, 0)

        # 4. Session B tries full-file Write after Read -> BLOCKED by shared-file guard
        bw = _hook("pre", self.cwd, "Write", "sess_BBB", fp)
        self.assertEqual(bw.returncode, 2)
        self.assertIn("RTGIT SHARED-FILE GUARD", bw.stderr)

        # 5. Session B uses surgical Edit after Read -> ALLOWED (LSN #2)
        self.assertEqual(_hook("pre", self.cwd, "Edit", "sess_BBB", fp).returncode, 0)
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write("print('v2')\n")
        self.assertEqual(_hook("post", self.cwd, "Edit", "sess_BBB", fp).returncode, 0)

        # 6. CLI log / audit / diff / rollback
        log_out = subprocess.run([sys.executable, CLI, "--cwd", self.cwd, "log"], capture_output=True, text=True, check=True).stdout
        self.assertIn("LSN #1", log_out)
        self.assertIn("LSN #2", log_out)

        audit_out = subprocess.run([sys.executable, CLI, "--cwd", self.cwd, "audit"], capture_output=True, text=True, check=True).stdout
        self.assertIn("2 edits | 1 files | 2 sessions", audit_out)
        self.assertIn("Hot shared files (1)", audit_out)

        diff_out = subprocess.run([sys.executable, CLI, "--cwd", self.cwd, "diff", "2"], capture_output=True, text=True, check=True).stdout
        self.assertIn("-print('v1')", diff_out)
        self.assertIn("+print('v2')", diff_out)

        subprocess.run([sys.executable, CLI, "--cwd", self.cwd, "rollback", "2"], check=True, capture_output=True)
        with open(fp, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "print('v1')\n")

        # Rolling back LSN #1 removes newly created file
        subprocess.run([sys.executable, CLI, "--cwd", self.cwd, "rollback", "1"], check=True, capture_output=True)
        self.assertFalse(os.path.exists(fp))

    def test_installer_merges_and_uninstalls_cleanly(self):
        cfg_dir = os.path.join(self.cwd, ".claude")
        os.makedirs(cfg_dir)
        cfg_fp = os.path.join(cfg_dir, "settings.json")
        with open(cfg_fp, "w", encoding="utf-8") as fh:
            json.dump({"env": {"FOO": "bar"}}, fh)

        subprocess.run([sys.executable, INSTALL, "--project", self.cwd], check=True, capture_output=True)
        with open(cfg_fp, encoding="utf-8") as fh:
            installed = json.load(fh)
        self.assertEqual(installed["env"]["FOO"], "bar")
        self.assertIn("PreToolUse", installed["hooks"])
        self.assertIn("PostToolUse", installed["hooks"])

        subprocess.run([sys.executable, INSTALL, "--project", self.cwd, "--uninstall"], check=True, capture_output=True)
        with open(cfg_fp, encoding="utf-8") as fh:
            removed = json.load(fh)
        self.assertEqual(removed["env"]["FOO"], "bar")
        self.assertNotIn("hooks", removed)


if __name__ == "__main__":
    unittest.main()
