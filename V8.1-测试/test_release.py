"""发布前核对母版、试跑副本及配置诊断。"""

import json
import hashlib
import shutil
import sys
import unittest
from pathlib import Path

from testlib import ENV, INSTALL, ROOT, V8Base, raw_run, run


class ReleaseTest(unittest.TestCase):
    def test_seed_is_complete_and_matches_templates(self):
        base = ROOT / "V8.1-母版"
        manifest = json.loads((base / ".agents/manifest.json").read_text("utf8"))
        self.assertTrue(manifest["seed"])
        self.assertEqual(manifest["version"], (base / "VERSION").read_text("utf8").strip())
        for rel, expected in manifest["files"].items():
            self.assertEqual(hashlib.sha256((base / rel).read_bytes()).hexdigest(), expected, rel)
        skip = {"__pycache__", ".ruff_cache", ".pytest_cache", ".mypy_cache"}
        for src in (ROOT / "V8.1-模板").glob("*/骨架"):
            copy = base / ".agents/templates" / src.parent.name
            self.assertEqual({p.relative_to(src): p.read_bytes() for p in src.rglob("*")
                              if p.is_file() and not (skip & set(p.parts))},
                             {p.relative_to(copy): p.read_bytes() for p in copy.rglob("*")
                              if p.is_file() and not (skip & set(p.parts))})

    def test_hook_interpreter_probe(self):
        result = run(["-c", "import install, sys; print(install._probe_python([sys.executable]))"],
                     cwd=INSTALL.parent)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), Path(sys._base_executable).resolve().as_posix())
        found = shutil.which("python3.12")
        if found and Path(found).parent == Path.home() / ".local/bin":
            result = run(["-c", "import install; print(install.resolve_hook_python())"],
                         cwd=INSTALL.parent, env={**ENV, "V8_HOOK_PYTHON": ""})
            self.assertEqual(result.stdout.strip(), "python3.12", result.stderr)

    def test_python_probe_requires_312(self):
        script = """import subprocess, sys
from unittest.mock import patch
import install
with patch('scaffold.subprocess.run') as proc:
    proc.return_value = subprocess.CompletedProcess(['old-python'], 1, '', '')
    assert install._probe_python(['old-python']) == ''
    assert 'sys.version_info<(3,12)' in proc.call_args.args[0][-1]
assert install._probe_python([sys.executable])
"""
        result = run(["-c", script], cwd=INSTALL.parent)
        self.assertEqual(result.returncode, 0, result.stderr)


class ConfigurationTest(V8Base):
    def test_missing_card_stops_before_writing(self):
        card = self.project / ".agents/project.json"
        card.rename(self.project / "saved.json")
        entry = self.project / "AGENTS.md"
        entry.rename(self.project / "saved.md")
        for args in (["status", self.project], ["upgrade", self.project, "--dry-run"],
                     ["upgrade", self.project]):
            with self.subTest(action=args[0]):
                result = run([INSTALL, *args], cwd=ROOT)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("恢复", result.stdout + result.stderr)
                self.assertIn(".agents/project.json", result.stdout + result.stderr)
                self.assertFalse(entry.exists())
        self.assertFalse(card.exists())
        self.assertNotIn("Traceback", self.check("--root", self.project).stderr)

    def test_invalid_card_stops_before_writing(self):
        self.write(".agents/project.json", "{")
        entry = self.project / "AGENTS.md"
        entry.rename(self.project / "original.md")
        result = run([INSTALL, "upgrade", self.project], cwd=ROOT)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(entry.exists())
        self.assertNotIn("Traceback", result.stderr)

    def test_card_version_drift_is_visible_and_repaired(self):
        path = self.project / ".agents/project.json"
        cfg = json.loads(path.read_text("utf8"))
        cfg.update(version="0.0.0", protected_paths=["2-代码区/demo-project/src"])
        path.write_text(json.dumps(cfg), "utf8")
        for action in ("status", "upgrade"):
            result = run([INSTALL, action, self.project, "--dry-run"] if action == "upgrade"
                         else [INSTALL, action, self.project], cwd=ROOT)
            self.assertIn("0.0.0", result.stdout)
            self.assertEqual(json.loads(path.read_text("utf8")), cfg)
        result = run([INSTALL, "upgrade", self.project], cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)
        cfg["version"] = (ROOT / "V8.1-母版/VERSION").read_text("utf8").strip()
        self.assertEqual(json.loads(path.read_text("utf8")), cfg)

    def test_unconfigured_checks_are_explicit(self):
        self.fixture_baseline(with_test=False)
        key = self.new_card()
        self.fixture_change()
        diagnosis = self.check()
        self.assertEqual(diagnosis.returncode, 0, diagnosis.stdout)
        self.assertIn("check_cmd", diagnosis.stdout)
        self.assertIn("protected_paths", diagnosis.stdout)
        self.assertNotIn("项目快查通过", diagnosis.stdout)
        refused = self.ledger("finish", key, "演示导出一条结果")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("尚未配置真实项目验证命令", refused.stdout)

    def test_cached_warning_and_configured_project(self):
        self.fixture_baseline(with_test=False)
        self.assertEqual(self.check().returncode, 0)
        cached = self.check("--staged")
        for token in ("沿用", "protected_paths", "check_cmd"):
            self.assertIn(token, cached.stdout)
        self.fixture_prepare_test()
        self.fixture_config(protected_paths=["2-代码区/demo-project/src/protected.py"])
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("项目快查通过", result.stdout)
        self.assertNotIn("未配置", result.stdout)

    def test_manifest_damage_leaves_project_untouched(self):
        path = self.write(".agents/manifest.json", "{}")
        result = run([INSTALL, "upgrade", self.project], cwd=ROOT)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("恢复", result.stderr)
        self.assertEqual(path.read_text("utf8"), "{}")
