"""升级备份只收录将改动的底座文件，失败时保留原状。"""

import hashlib
import json
from zipfile import ZipFile

from testlib import INSTALL, ROOT, V8Base, run


class UpgradeBackupTest(V8Base):
    manifest = ".agents/manifest.json"
    card = ".agents/project.json"

    def setUp(self):
        super().setUp()
        self.backups = self.project.parent / "V8.1-升级备份"

    def upgrade(self, *args):
        return run([INSTALL, "upgrade", self.project, *args], cwd=ROOT)

    def test_only_changed_files_and_restore_list(self):
        self.write("2-代码区/demo-project/demo.py", "amount = 10\n")
        self.write("规则/03-检查与提交.md", "# 项目定制规则\n")
        (self.project / "AGENTS.md").rename(self.project / "local.md")
        obsolete = ".agents/scripts/old_helper.py"
        old = self.write(obsolete, "# 旧脚本\n")
        manifest = json.loads((self.project / self.manifest).read_text("utf8"))
        manifest["files"][obsolete] = hashlib.sha256(old.read_bytes()).hexdigest()
        self.write("VERSION", "0.0.0\n")
        manifest["files"]["VERSION"] = hashlib.sha256((self.project / "VERSION").read_bytes()).hexdigest()
        self.write(self.manifest, json.dumps(manifest))
        before = {name: (self.project / name).read_bytes()
                  for name in (self.manifest, self.card, obsolete, "VERSION")}
        self.assertEqual(self.upgrade("--dry-run").returncode, 0)
        self.assertFalse(self.backups.exists())
        result = self.upgrade()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archives = list(self.backups.glob("*.zip"))
        self.assertEqual(len(archives), 1)
        self.assertIn(str(archives[0]), result.stdout)
        with ZipFile(archives[0]) as archive:
            self.assertEqual(set(archive.namelist()), {*before, "恢复清单.json"})
            for name, data in before.items():
                self.assertEqual(archive.read(name), data)
            self.assertEqual(json.loads(archive.read("恢复清单.json"))["新增路径"], ["AGENTS.md"])
        self.assertEqual(self.upgrade().returncode, 0)
        self.assertEqual(list(self.backups.glob("*.zip")), archives)

    def test_backup_failure_prevents_writes(self):
        entry = self.project / "AGENTS.md"
        entry.rename(self.project / "saved.md")
        self.backups.write_text("占位文件", "utf8")
        result = self.upgrade()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("备份", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(entry.exists())

    def test_invalid_manifest_paths_refused(self):
        manifest = json.loads((self.project / self.manifest).read_text("utf8"))
        for rel in ("../other.py", "2-代码区/demo-project/demo.py", ".agents/scripts/demo.key"):
            data = {**manifest, "files": {**manifest["files"], rel: "0" * 64}}
            self.write(self.manifest, json.dumps(data))
            result = self.upgrade()
            self.assertNotEqual(result.returncode, 0, rel)
            self.assertIn("路径", result.stderr)
            self.assertFalse(self.backups.exists())
