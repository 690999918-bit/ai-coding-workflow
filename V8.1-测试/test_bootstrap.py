"""复制母版后在独立目录初始化、保护原件和接续项目。"""

import json
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_context_hook import HookFixture
from testlib import INSTALL, ROOT, python312_dir, raw_run, run

BASE = ROOT / "V8.1-母版"
BOOT = ".agents/scripts/bootstrap.py"
CARD = ".agents/project.json"
MAP = "1-中文记忆库/00-项目总览与代码地图.md"


class BootstrapTest(HookFixture, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="独立 副本 ")
        self.addCleanup(tmp.cleanup)
        self.root = shutil.copytree(BASE, Path(tmp.name) / "销售 报表")
        self.python_dir = python312_dir()

    def card(self):
        return json.loads((self.root / CARD).read_text("utf8"))

    def start(self, template="python-tool", *options):
        result = run([BOOT, "--slug", "demo-project", "--template", template,
                      "--goal", "报表导出", *options], cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_copy_alone_initializes_a_git_project_and_both_adapters(self):
        self.start()
        cfg = self.card()
        self.assertTrue(cfg["project_id"])
        self.assertEqual((cfg["name"], cfg["slug"]), (self.root.name, "demo-project"))
        overview = (self.root / MAP).read_text("utf8")
        for word in (self.root.name, "demo-project", "报表导出"):
            self.assertIn(word, overview)
        self.assertTrue((self.root / "2-代码区/demo-project/src/demo_project/__init__.py").is_file())
        repo = raw_run(["git", "rev-parse", "--show-toplevel"], cwd=self.root)
        self.assertEqual(Path(repo.stdout.strip()).resolve(), self.root.resolve())
        hooks = raw_run(["git", "config", "--local", "--get", "core.hooksPath"], cwd=self.root)
        self.assertEqual(hooks.stdout.strip(), ".agents/hooks")
        result = run([".agents/scripts/check.py"], cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.run_ledger("new", "跨会话核验", "--goal", "两端能接续")
        codex = self.run_codex("SessionStart", {"session_id": "copy"})
        agy = self.run_agy("SessionStart", {"conversationId": "copy"})
        self.assertIn("跨会话核验", codex["hookSpecificOutput"]["additionalContext"])
        self.assertIn("跨会话核验", agy["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_repeat_then_move_keeps_identity_source_and_work(self):
        self.start("web-static")
        entry = "2-代码区/demo-project/index.html"
        (self.root / entry).write_text("<title>新报表</title>", "utf8")
        self.run_ledger("new", "保留原有进度", "--goal", "任务还在")
        paths = [CARD, MAP, ".agents/manifest.json", entry, ".git/config"]
        before = {name: (self.root / name).read_bytes() for name in paths}
        for move in (False, True):
            if move:
                destination = self.root.parent / "搬迁目录" / "改名后"
                destination.parent.mkdir()
                self.root = self.root.rename(destination)
            result = run([BOOT], cwd=self.root)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual({p: (self.root / p).read_bytes() for p in paths}, before)
            self.assertIn("保留原有进度", self.run_ledger("pending"))
        status = run([INSTALL, "status", self.root], cwd=ROOT)
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertIn("可补 0", status.stdout)
        dry = run([INSTALL, "upgrade", self.root, "--dry-run"], cwd=ROOT)
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("没有需要写入的更新", dry.stdout)

    def test_layer_template_from_copy(self):
        self.start("web-fullstack", "--layout", "layer")
        backend = self.root / "2-代码区/demo-project/backend"
        self.assertEqual({p.name for p in backend.iterdir()}, {"api", "services", "storage", "channels"})
        self.assertEqual(self.card()["code_layout"], "layer")

    def test_framework_keeps_own_structure(self):
        self.start("framework", "--framework", "Vue 3")
        self.assertEqual(self.card()["framework"], "Vue 3")
        self.assertFalse((self.root / "2-代码区/demo-project/web").exists())

    def assert_refused(self):
        self.assertTrue((self.root / BOOT).is_file())
        before = [(self.root / name).read_bytes() for name in (CARD, MAP)]
        result = run([BOOT, "--slug", "demo-project", "--template", "python-tool",
                      "--goal", "报表导出"], cwd=self.root)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual([(self.root / name).read_bytes() for name in (CARD, MAP)], before)
        self.assertFalse((self.root / ".git").exists())

    def test_refuse_master(self):
        self.root = self.root.rename(self.root.parent / "V8.1-母版")
        self.assert_refused()

    def test_refuse_parent_repo(self):
        parent = self.root.parent
        result = raw_run(["git", "init", "-q"], cwd=parent)
        self.assertEqual(result.returncode, 0, result.stderr)
        config = parent / ".git/config"
        before = config.read_bytes()
        self.assert_refused()
        self.assertEqual(config.read_bytes(), before)

    def test_refuse_existing_code(self):
        source = self.root / "2-代码区/demo-project/src/demo_project/__init__.py"
        source.parent.mkdir(parents=True)
        source.write_text("value = 42\n", "utf8")
        self.assert_refused()
        self.assertEqual(source.read_text("utf8"), "value = 42\n")

    def test_refuse_existing_task(self):
        task = self.root / "1-中文记忆库/正在干的活/任务单-20261216-01.md"
        task.write_text("# 已有项目的任务\n", "utf8")
        self.assert_refused()
        self.assertEqual(task.read_text("utf8"), "# 已有项目的任务\n")

    def test_two_sessions_create_only_one_project(self):
        def start_session(slug):
            return run([BOOT, "--slug", slug, "--template", "python-tool", "--goal", "并行报表"],
                       cwd=self.root)

        slugs = ("report-one", "report-two")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(start_session, slugs))
        self.assertTrue(any(r.returncode == 0 for r in results), [r.stdout + r.stderr for r in results])
        for result in results:
            self.assertNotIn("Traceback", result.stderr)
        cfg = self.card()
        self.assertIn(cfg["slug"], slugs)
        self.assertTrue(cfg["project_id"])
        self.assertIn(cfg["slug"], (self.root / MAP).read_text("utf8"))
        self.assertEqual([d.name for d in (self.root / "2-代码区").iterdir() if d.is_dir()], [cfg["slug"]])
        check = run([".agents/scripts/check.py"], cwd=self.root)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
