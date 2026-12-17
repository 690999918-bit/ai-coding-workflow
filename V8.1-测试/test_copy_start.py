"""独立副本的会话入口、中断重试和保护检查。"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from testlib import ROOT, run


class CopyStartTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "示例 客户"
        shutil.copytree(ROOT / "V8.1-母版", self.root)
        self.script = ".agents/scripts/bootstrap.py"
        self.manifest = self.root / ".agents/manifest.json"

    def test_session_start_read_only_then_resume(self):
        events = ({"hook_event_name": "SessionStart", "session_id": "demo"},
                  {"hookEventName": "SessionStart", "conversationId": "demo"})
        before = set(self.root.rglob("*"))
        for event in events:
            result = run([".agents/scripts/context_hook.py"], cwd=self.root, stdin=json.dumps(event))
            self.assertIn("bootstrap.py", result.stdout)
        blocked = run([".agents/scripts/ledger.py", "new", "不可抢跑"], cwd=self.root)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertEqual(before, set(self.root.rglob("*")))
        result = run([self.script, "--slug", "client", "--template", "framework",
                      "--framework", "Vue 3", "--goal", "管理客户"], cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for event in events:
            result = run([".agents/scripts/context_hook.py"], cwd=self.root, stdin=json.dumps(event))
            self.assertIn("示例 客户", result.stdout)
            self.assertNotIn("bootstrap.py", result.stdout)

    def interrupt(self):
        code = ("import sys,os;sys.path.insert(0,'.agents/scripts');import bootstrap;"
                "bootstrap.verify=lambda *args:os._exit(33);"
                "bootstrap.main(['--slug','demo','--template','web-static','--goal','介绍页'])")
        result = run(["-c", code], cwd=self.root)
        self.assertEqual(result.returncode, 33, result.stderr)
        self.assertIn("initializing", json.loads(self.manifest.read_text("utf8")))
        return self.root / "2-代码区/demo/index.html"

    def test_restart_after_process_exit(self):
        page = self.interrupt()
        before = page.stat().st_mtime_ns
        result = run([self.script], cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("initializing", json.loads(self.manifest.read_text("utf8")))
        self.assertEqual(before, page.stat().st_mtime_ns)

    def test_interrupted_manual_change_preserved(self):
        page = self.interrupt()
        page.write_text("已有内容", "utf8")
        result = run([self.script], cwd=self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(page.read_text("utf8"), "已有内容")

    def test_changed_project_card_is_not_overwritten(self):
        path = self.root / ".agents/project.json"
        data = json.loads(path.read_text("utf8"))
        data["name"] = "已使用"
        path.write_text(json.dumps(data), "utf8")
        result = run([self.script, "--slug", "demo", "--template", "none"], cwd=self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(path.read_text("utf8")), data)
        self.assertFalse((self.root / ".git").exists())

    def test_first_use_guard_does_not_write(self):
        event = {"hook_event_name": "PreToolUse", "session_id": "demo", "tool_input": {"command": "git push"}}
        before = set(self.root.rglob("*"))
        result = run([".agents/scripts/context_hook.py"], cwd=self.root, stdin=json.dumps(event))
        self.assertIn("deny", result.stdout)
        self.assertEqual(before, set(self.root.rglob("*")))

    def test_missing_manifest_blocks_ledger(self):
        self.manifest.rename(self.root / "saved.json")
        result = run([".agents/scripts/ledger.py", "new", "错误开工"], cwd=self.root)
        self.assertNotEqual(result.returncode, 0)

    def test_new_file_during_setup_is_never_overwritten(self):
        code = ("import sys;sys.path.insert(0,'.agents/scripts');import bootstrap as b;"
                "old=b.setup_git;p=b.ROOT/'2-代码区/demo/index.html';"
                "b.setup_git=lambda:(old(),p.parent.mkdir(parents=True),p.write_text('manual'));"
                "sys.exit(b.main(['--slug','demo','--template','web-static']))")
        result = run(["-c", code], cwd=self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "2-代码区/demo/index.html").read_text(), "manual")

    def test_restart_after_interrupted_atomic_write(self):
        code = ("import sys,os;sys.path.insert(0,'.agents/scripts');import bootstrap as b;"
                "os.replace=lambda *args:os._exit(44);"
                "b.main(['--slug','demo','--template','web-static'])")
        result = run(["-c", code], cwd=self.root)
        self.assertEqual(result.returncode, 44)
        result = run([self.script, "--slug", "demo", "--template", "web-static"], cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_tool_cache_dirs_do_not_break_bootstrap(self):
        cache_tag = self.root / ".agents/templates/python-tool/.ruff_cache/CACHEDIR.TAG"
        cache_tag.parent.mkdir(parents=True, exist_ok=True)
        cache_tag.write_text("Signature: 8a477f597d28d172789f06886806bc55\n", "utf8")
        result = run([self.script, "--slug", "demo", "--template", "python-tool", "--goal", "缓存免疫"], cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.root / "2-代码区/demo/.ruff_cache").exists())
