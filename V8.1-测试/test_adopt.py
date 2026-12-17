"""旧项目（无现代安装记录及已有代码目录）安全接入 V8.0 底座测试。"""

import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from testlib import INSTALL, ROOT, run


class AdoptTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base_tmp = Path(tmp.name)
        self.legacy = self.base_tmp / "旧版报表工具"
        self.legacy.mkdir()

    def write(self, rel, text):
        path = self.legacy / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def populate_legacy_project(self):
        self.write("AGENTS.md", "# 历史项目开发入口\n")
        self.write(".gitignore", "*.log\ncustom_cache/\n")
        self.write(".agents/scripts/check_commit_hook.py", "# v6.4 hook\n")
        self.write(".agents/scripts/test_v63.py", "# v6.3 test\n")
        self.write(".agents/scripts/ledger.py", "# v6.4 ledger\n")
        guard = {"check_cmd": "git --version",
                 "guard_files": [".agents/scripts/check_commit_hook.py", "2-代码区/old-tool/src/old_tool/core.py"]}
        self.write(".agents/project-guard.json", json.dumps(guard, ensure_ascii=False))
        self.write("1-中文记忆库/00-项目总览与代码地图.md", "# 项目总览\n\n- 中文名：旧版报表工具\n- 英文标识：old-tool\n")
        self.write("1-中文记忆库/01-项目底线与避坑记录.md", "# 底线\n\n- 严禁导出真实客户手机号\n")
        self.write("1-中文记忆库/02-公共字段库.md", "# 旧字段库\n")
        self.write("1-中文记忆库/当前功能板块/报表.md", "# 报表规则\n")
        long_code = '"""历史超长模块。"""\n' + "\n".join(f"VALUE_{i} = {i}" for i in range(510)) + "\n"
        self.write("2-代码区/old-tool/src/old_tool/core.py", long_code)

    def test_adopt_legacy_preserves_code_memory_and_integrates_upgrade(self):
        self.populate_legacy_project()
        dry = run([INSTALL, "adopt", self.legacy, "--slug", "old-tool",
                   "--template", "python-tool", "--dry-run"], cwd=ROOT)
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertFalse((self.legacy / ".agents/manifest.json").exists())
        self.assertFalse((self.base_tmp / "V8.1-升级备份").exists())

        res = run([INSTALL, "adopt", self.legacy, "--slug", "old-tool", "--template", "python-tool"], cwd=ROOT)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("旧公共字段库已保留", res.stdout)
        self.assertFalse((self.legacy / ".agents/scripts/check_commit_hook.py").exists())
        self.assertFalse((self.legacy / ".agents/scripts/test_v63.py").exists())
        self.assertIn("custom_cache/", (self.legacy / ".gitignore").read_text("utf-8"))
        self.assertIn("严禁导出真实客户手机号", (self.legacy / "1-中文记忆库/01-项目底线与避坑记录.md").read_text("utf-8"))
        self.assertTrue((self.legacy / "1-中文记忆库/02-当前有效业务规则.md").is_file())
        self.assertTrue((self.legacy / "1-中文记忆库/05-公共字段库.md").is_file())

        card = json.loads((self.legacy / ".agents/project.json").read_text("utf-8"))
        self.assertEqual(card["check_cmd"], "git --version")
        self.assertEqual(card["protected_paths"], ["2-代码区/old-tool/src/old_tool/core.py"])

        backups = list((self.base_tmp / "V8.1-升级备份").glob("*.zip"))
        self.assertEqual(len(backups), 1)
        with ZipFile(backups[0]) as zf:
            self.assertIn("AGENTS.md", zf.namelist())
            self.assertIn(".agents/scripts/check_commit_hook.py", zf.namelist())

        base_res = run([".agents/scripts/check.py", "--baseline"], cwd=self.legacy)
        self.assertEqual(base_res.returncode, 0, base_res.stdout + base_res.stderr)
        chk_res = run([".agents/scripts/check.py"], cwd=self.legacy)
        self.assertEqual(chk_res.returncode, 0, chk_res.stdout + chk_res.stderr)

        status = run([INSTALL, "status", self.legacy], cwd=ROOT)
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertIn("项目改过：.gitignore", status.stdout)
        upg = run([INSTALL, "upgrade", self.legacy, "--dry-run"], cwd=ROOT)
        self.assertEqual(upg.returncode, 0, upg.stdout + upg.stderr)
        self.assertIn("没有需要写入的更新", upg.stdout)

    def test_refuse_empty_or_already_v8_or_master(self):
        empty = self.base_tmp / "空目录"
        empty.mkdir()
        self.assertNotEqual(run([INSTALL, "adopt", empty, "--slug", "demo", "--template", "none"], cwd=ROOT).returncode, 0)
        self.assertNotEqual(run([INSTALL, "adopt", ROOT / "V8.1-母版", "--slug", "demo", "--template", "none"], cwd=ROOT).returncode, 0)
        self.write("README.md", "# 已有项目\n")
        self.assertNotEqual(run([INSTALL, "adopt", self.legacy, "--slug", "demo", "--template", "framework"], cwd=ROOT).returncode, 0)
        ok = run([INSTALL, "adopt", self.legacy, "--slug", "demo", "--template", "framework", "--framework", "FastAPI"], cwd=ROOT)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        again = run([INSTALL, "adopt", self.legacy, "--slug", "demo", "--template", "none"], cwd=ROOT)
        self.assertNotEqual(again.returncode, 0)

    def test_backup_failure_aborts_without_modifying_legacy(self):
        self.write("AGENTS.md", "# 历史原件\n")
        (self.base_tmp / "V8.1-升级备份").write_text("占用备份路径", encoding="utf-8")
        res = run([INSTALL, "adopt", self.legacy, "--slug", "demo", "--template", "none"], cwd=ROOT)
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual((self.legacy / "AGENTS.md").read_text("utf-8"), "# 历史原件\n")
        self.assertFalse((self.legacy / ".agents/manifest.json").exists())
