"""V8.0 底座自测：模板布局与提醒体检。"""

import json
import tempfile
import unittest
from pathlib import Path

from testlib import INSTALL, ROOT, V8Base, run


class TestTemplates(unittest.TestCase):
    def make_project(self, template):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project = Path(tmp.name) / "demo"
        result = run([INSTALL, "init", project, "--name", "演示项目",
                      "--slug", "demo-project", "--template", template], cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return project

    def write(self, project, rel, text):
        path = project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def check(self, project, *args):
        return run([".agents/scripts/check.py", *args], cwd=project)

    def test_web_fullstack_skeleton_and_blocks(self):
        project = self.make_project("web-fullstack")
        for rel in ("2-代码区/demo-project/web/views/.gitkeep",
                    "2-代码区/demo-project/backend/modules/.gitkeep",
                    "2-代码区/demo-project/backend/common/.gitkeep",
                    "2-代码区/demo-project/web/index.html"):
            self.assertTrue((project / rel).is_file(), rel)
        card = json.loads((project / ".agents/project.json").read_text("utf-8"))
        self.assertEqual(card["code_template"], "web-fullstack")
        self.assertEqual(self.check(project).returncode, 0, self.check(project).stdout)
        self.write(project, "2-代码区/demo-project/web/views/reports/report.js", "export const report = 1;\n")
        self.write(project, "2-代码区/demo-project/web/components/common/table.js", "export const table = 1;\n")
        self.write(project, "2-代码区/demo-project/backend/modules/reports/service.py", "def build():\n    return 1\n")
        self.write(project, "2-代码区/demo-project/tests/backend/test_reports.py", "def test_build():\n    assert True\n")
        good = self.check(project)
        self.assertEqual(good.returncode, 0, good.stdout)
        self.write(project, "2-代码区/demo-project/web/bad-page.js", "export const x = 1;\n")
        self.write(project, "2-代码区/demo-project/web/test_login.js", "export const y = 1;\n")
        self.write(project, "2-代码区/demo-project/web/helper.py", "x = 1\n")
        self.write(project, "2-代码区/demo-project/backend/main.py", "x = 1\n")
        self.write(project, "2-代码区/demo-project/backend/modules/loose.py", "x = 1\n")
        self.write(project, "2-代码区/demo-project/backend/modules/BadModule/service.py", "x = 1\n")
        self.write(project, "2-代码区/other/loose.py", "x = 1\n")
        result = self.check(project)
        self.assertEqual(result.returncode, 1)
        for word in ("bad-page.js", "测试移到 tests/frontend/", "后端代码或脚本移到 backend/",
                     "后端按 common/ modules/<模块>/ channels/ 分层", "modules/ 下先按功能模块建子目录",
                     "功能模块目录用英文小写短名", "2-代码区/demo-project/ 下"):
            self.assertIn(word, result.stdout)

    def test_web_static_skeleton_and_blocks(self):
        project = self.make_project("web-static")
        self.assertTrue((project / "2-代码区/demo-project/index.html").is_file())
        self.assertEqual(self.check(project).returncode, 0, self.check(project).stdout)
        self.write(project, "2-代码区/demo-project/views/home.js", "export const home = 1;\n")
        self.assertEqual(self.check(project).returncode, 0, self.check(project).stdout)
        self.write(project, "2-代码区/demo-project/extra.js", "export const extra = 1;\n")
        self.write(project, "2-代码区/demo-project/components/test_chart.js", "export const chart = 1;\n")
        result = self.check(project)
        self.assertEqual(result.returncode, 1)
        self.assertIn("根目录只放 index.html、main.js", result.stdout)
        self.assertIn("测试移到 tests/frontend/", result.stdout)

    def test_python_tool_skeleton_and_blocks(self):
        project = self.make_project("python-tool")
        self.assertTrue((project / "2-代码区/demo-project/src/demo_project/__init__.py").is_file())
        self.assertIn('name = "demo_project"', (project / "2-代码区/demo-project/pyproject.toml").read_text("utf-8"))
        self.assertEqual(self.check(project).returncode, 0, self.check(project).stdout)
        self.write(project, "2-代码区/demo-project/src/demo_project/calc.py", "def add(a, b):\n    return a + b\n")
        self.write(project, "2-代码区/demo-project/tests/test_calc.py", "def test_add():\n    assert True\n")
        good = self.check(project)
        self.assertEqual(good.returncode, 0, good.stdout)
        self.write(project, "2-代码区/demo-project/helper.py", "x = 1\n")
        self.write(project, "2-代码区/demo-project/src/loose.py", "x = 1\n")
        result = self.check(project)
        self.assertEqual(result.returncode, 1)
        self.assertIn("源码放 src/<包名>/", result.stdout)
        self.assertIn("源码放进 src/<包名>/ 里", result.stdout)

    def test_layered_layout_compatible(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project = Path(tmp.name) / "legacy"
        result = run([INSTALL, "init", project, "--name", "老项目", "--slug", "demo-project",
                      "--template", "web-fullstack", "--layout", "layer"], cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        backend = project / "2-代码区/demo-project/backend"
        self.assertEqual({p.name for p in backend.iterdir()}, {"api", "services", "storage", "channels"})
        self.assertTrue(all((p / ".gitkeep").is_file() for p in backend.iterdir()))
        for rel in ("2-代码区/demo-project/backend/api/routes.py",
                    "2-代码区/demo-project/backend/services/reporting.py",
                    "2-代码区/demo-project/backend/storage/schema.py",
                    "2-代码区/demo-project/backend/channels/reader.py",
                    "2-代码区/demo-project/web/views/report-center.js",
                    "2-代码区/demo-project/tests/backend/test_api.py"):
            path = project / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("def f():\n    return 1\n" if rel.endswith(".py") else "export const x = 1;\n", "utf-8")
        good = self.check(project)
        self.assertEqual(good.returncode, 0, good.stdout)
        self.write(project, "2-代码区/demo-project/backend/loose.py", "x = 1\n")
        self.write(project, "2-代码区/demo-project/backend/modules/reports/service.py", "x = 1\n")
        bad = self.check(project)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("后端按 api/ services/ storage/ channels/ 分层", bad.stdout)

    def test_module_not_registered_warns(self):
        project = self.make_project("web-fullstack")
        self.write(project, "2-代码区/demo-project/backend/modules/reports/service.py", "x = 1\n")
        result = self.check(project)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("模块登记", result.stdout)
        self.assertIn("reports", result.stdout)
        map_path = project / "1-中文记忆库/00-项目总览与代码地图.md"
        map_path.write_text(map_path.read_text("utf-8") + "\n| 报表 | reports | 待填 | 待填 | 待填 | 待填 |\n", "utf-8")
        again = self.check(project)
        self.assertNotIn("模块登记", again.stdout)

    def test_framework_template_follows_official_structure(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project = Path(tmp.name) / "tp5"
        result = run([INSTALL, "init", project, "--name", "TP5项目", "--slug", "shop-admin",
                      "--template", "framework", "--framework", "ThinkPHP 5"], cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        card = json.loads((project / ".agents/project.json").read_text("utf-8"))
        self.assertEqual(card["code_template"], "framework")
        self.assertEqual(card["framework"], "ThinkPHP 5")
        self.assertIn("官方目录", result.stdout)
        for rel, text in (
            ("2-代码区/shop-admin/application/index/controller/Index.php", "<?php\nclass Index\n{\n}\n"),
            ("2-代码区/shop-admin/application/common/model/User.php", "<?php\nclass User\n{\n}\n"),
            ("2-代码区/shop-admin/public/index.php", "<?php\n"),
            ("2-代码区/shop-admin/config/app.php", "<?php\nreturn [];\n"),
            ("2-代码区/shop-admin/route/route.php", "<?php\nreturn [];\n"),
            ("2-代码区/shop-admin/extend/tool/Helper.php", "<?php\nclass Helper\n{\n}\n"),
        ):
            path = project / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, "utf-8")
        good = run([".agents/scripts/check.py"], cwd=project)
        self.assertEqual(good.returncode, 0, good.stdout)
        self.assertNotIn("目录模板", good.stdout)
        runtime_dir = project / "2-代码区/shop-admin/runtime/cache"
        runtime_dir.mkdir(parents=True, exist_ok=True)
        (runtime_dir / "temp.php").write_text("<?php\n", "utf-8")
        warned = run([".agents/scripts/check.py"], cwd=project)
        self.assertEqual(warned.returncode, 0, warned.stdout)
        self.assertIn("运行数据", warned.stdout)
        self.assertIn("runtime", warned.stdout)

    def test_unknown_template_rejected(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        result = run([INSTALL, "init", Path(tmp.name) / "demo", "--name", "演示",
                      "--slug", "demo", "--template", "bad"], cwd=ROOT)
        self.assertNotEqual(result.returncode, 0)


class TestWarnings(V8Base):
    def test_doc_health_warns_without_blocking(self):
        self.write("2-代码区/demo-project/docs/模块总表.md",
                   "# 总表\n\n| 模块 | 文件 |\n| --- | --- |\n| 报表 | `missing_part.py` |\n\n见[旧文档](./不存在.md)\n")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("文档体检", result.stdout)
        self.assertIn("missing_part.py", result.stdout)
        self.assertIn("不存在.md", result.stdout)

    def test_runtime_dir_warns(self):
        self.write("2-代码区/demo-project/.local-auth/browser/cache.bin", "x")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("运行数据", result.stdout)
        self.assertIn(".local-auth", result.stdout)

    def test_long_function_warns(self):
        body = "def big():\n" + "".join(f"    x{number} = {number}\n" for number in range(70)) + "    return 0\n"
        self.write("2-代码区/demo-project/src/big.py", body)
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("代码风格", result.stdout)
        self.assertIn("超过 60 行", result.stdout)

    def test_density_warns_over_15_files(self):
        for number in range(16):
            self.write(f"2-代码区/demo-project/views/page-{number:02d}.js", "export const x = 1;\n")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("目录密度", result.stdout)
        self.assertIn("16 个代码文件", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=1)
