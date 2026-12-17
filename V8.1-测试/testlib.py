"""测试公共：路径、子进程执行、临时项目夹具。"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "V8.1-工具" / "install.py"


def python312_dir():
    for cmd in ("python3.12", "python3", "python"):
        found = shutil.which(cmd)
        if found and "windowsapps" not in found.lower():
            return Path(found).parent
    home = Path.home()
    fallbacks = (
        *(home / ".local" / "bin" / name for name in ("python3.12.exe", "python3.12", "python.exe", "python3")),
        *(home / f"AppData/Local/Programs/Python/Python31{v}/python.exe" for v in (3, 2, 1, 0)),
        home / ".cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe",
    )
    for candidate in fallbacks:
        if candidate.is_file():
            return candidate.parent
    exe = Path(sys.executable).resolve()
    return exe.parent if exe.is_file() else None


def git_dir():
    found = shutil.which("git")
    if found:
        return Path(found).parent
    candidates = (
        Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/native/git/cmd/git.exe",
        Path("C:/Program Files/Git/cmd/git.exe"),
        Path.home() / "AppData/Local/Programs/Git/cmd/git.exe",
    )
    for item in candidates:
        if item.is_file():
            return item.parent
    return None


def _build_env():
    extra = [str(d) for d in (python312_dir(), git_dir()) if d is not None]
    path_val = os.pathsep.join([*extra, os.environ.get("PATH", "")])
    return {**os.environ, "PATH": path_val, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


ENV = _build_env()
os.environ["PATH"] = ENV["PATH"]


def raw_run(args, cwd, env=None, stdin=None):
    return subprocess.run(
        [str(a) for a in args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
        errors="replace", env=env or ENV, input=stdin, check=False,
    )


def run(args, cwd, env=None, stdin=None):
    return raw_run([sys.executable, "-B", "-X", "utf8", *args], cwd=cwd, env=env, stdin=stdin)


class V8Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name) / "demo"
        result = run([INSTALL, "init", self.project, "--name", "演示项目",
                      "--slug", "demo-project", "--template", "none"], cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def ledger(self, *args):
        return run([".agents/scripts/ledger.py", *args], cwd=self.project)

    def check(self, *args):
        return run([".agents/scripts/check.py", *args], cwd=self.project)

    def new_card(self, goals=("导出能成功",), title="测试主题"):
        args = ["new", title]
        for goal in goals:
            args += ["--goal", goal]
        result = self.ledger(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return re.search(r"已建单 (\d{8}-\d{2})", result.stdout).group(1)

    def card_path(self, key, archived=False):
        sub = "历史归档" if archived else "正在干的活"
        matches = sorted((self.project / "1-中文记忆库" / sub).glob(f"任务单-{key}*.md"))
        return matches[0] if matches else None

    fixture_source = "2-代码区/demo-project/src/fixture_logic.py"
    fixture_test = "2-代码区/demo-project/tests/test_fixture_logic.py"

    def fixture_git(self, *args, ok=True):
        res = raw_run(["git", *args], cwd=self.project)
        if ok:
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res

    def fixture_config(self, **updates):
        path = self.project / ".agents/project.json"
        cfg = json.loads(path.read_text("utf8"))
        cfg.update(updates)
        path.write_text(json.dumps(cfg, ensure_ascii=False), "utf8")

    def fixture_prepare_test(self):
        self.write(self.fixture_source, "def total():\n    return 1\n")
        self.write(self.fixture_test, 'import runpy\nfrom pathlib import Path\nassert runpy.run_path(str(Path(__file__).parents[1] / "src/fixture_logic.py"))["total"]() >= 1\n')
        self.fixture_config(check_cmd=f'"{sys.executable}" -B {self.fixture_test}')

    def fixture_baseline(self, with_test=True):
        """测试夹具的初始快照，不是正常项目的交付命令。"""
        if with_test:
            self.fixture_prepare_test()
        self.fixture_git("init", "-q", "-b", "main")
        self.fixture_git("config", "user.name", "Fixture")
        self.fixture_git("config", "user.email", "fixture@example.invalid")
        self.fixture_git("add", ".")
        self.fixture_git("commit", "-qm", "fixture baseline")
        if os.name != "nt":
            for name in ("pre-commit", "commit-msg"):
                path = self.project / ".agents/hooks" / name
                path.chmod(path.stat().st_mode | 0o111)
        self.fixture_git("config", "core.hooksPath", ".agents/hooks")

    def fixture_change(self, value=2):
        self.write(self.fixture_source, f"def total():\n    return {value}\n")
        self.fixture_git("add", self.fixture_source)

    def fixture_finish(self, key, *evidence):
        res = self.ledger("finish", key, *evidence)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res

    def fixture_review(self, key, reject=False):
        text = self.card_path(key).read_text("utf8")
        version = re.search(r"验收指纹：([0-9a-f]{64})", text).group(1)
        args = ["review", key, "测试夹具：核对实际暂存差异和测试", "--reviewer", "fixture-reviewer", "--version", version]
        if reject:
            args.append("--reject")
        res = self.ledger(*args)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res

    def fixture_stage_card(self, key):
        self.fixture_git("add", str(self.card_path(key).relative_to(self.project)))

    def fixture_commit(self, key):
        self.fixture_stage_card(key)
        return self.fixture_git("commit", "-qm", f"fix: [{key}] 验证功能")

    def fixture_archive(self, key):
        res = self.ledger("archive", key, "--owner-confirm", f"确认验收 {key}")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res
