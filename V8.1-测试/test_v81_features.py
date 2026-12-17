"""V8.1 新增能力专项测试：三端通用（含 Claude Code）、全技术栈依赖挂载、降噪与精准风险定级。"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from testlib import INSTALL, ROOT, V8Base, raw_run, run


class V81ThreeClientTest(V8Base):
    def test_claude_adapter_and_entry_installed_and_protected(self):
        self.assertTrue((self.project / "CLAUDE.md").is_file())
        self.assertTrue((self.project / "GEMINI.md").is_file())
        settings = json.loads((self.project / ".claude/settings.json").read_text("utf8"))
        hooks = settings["hooks"]
        for event in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PreCompact", "Stop"):
            self.assertIn(event, hooks)
        self.assertEqual(hooks["PreToolUse"][0]["matcher"], "Bash")
        self.fixture_baseline()
        self.fixture_git("rm", "--cached", "-q", "CLAUDE.md")
        res = self.check("--staged")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("核心入口", res.stdout)

    def test_claude_hook_session_guard_confirm_and_usage(self):
        self.new_card(title="克劳德三端验证")
        # 1. SessionStart 识别 Claude Code（permission_mode 特征）
        start = run([".agents/scripts/context_hook.py"], cwd=self.project, stdin=json.dumps({
            "hook_event_name": "SessionStart",
            "session_id": "claude-s1",
            "permission_mode": "default",
        }))
        self.assertEqual(start.returncode, 0, start.stderr)
        out = json.loads(start.stdout)
        self.assertIn("V8.1 开工简报", out["hookSpecificOutput"]["additionalContext"])
        self.assertIn("克劳德三端验证", out["hookSpecificOutput"]["additionalContext"])

        # 2. PreToolUse 拦截危险命令 + UserPromptSubmit 8位确认码一次性放行
        blocked = run([".agents/scripts/context_hook.py"], cwd=self.project, stdin=json.dumps({
            "hook_event_name": "PreToolUse",
            "session_id": "claude-s1",
            "permission_mode": "default",
            "cwd": str(self.project),
            "tool_input": {"command": "git push origin main"},
        }))
        b_out = json.loads(blocked.stdout)
        reason = b_out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertEqual(b_out["hookSpecificOutput"]["permissionDecision"], "deny")
        code = re.search(r"确认执行 ([0-9a-f]{8})", reason).group(1)

        approved = run([".agents/scripts/context_hook.py"], cwd=self.project, stdin=json.dumps({
            "hook_event_name": "UserPromptSubmit",
            "session_id": "claude-s1",
            "permission_mode": "default",
            "prompt": f"确认执行 {code}",
        }))
        self.assertIn("原样重试", json.loads(approved.stdout)["hookSpecificOutput"]["additionalContext"])

        retry = run([".agents/scripts/context_hook.py"], cwd=self.project, stdin=json.dumps({
            "hook_event_name": "PreToolUse",
            "session_id": "claude-s1",
            "permission_mode": "default",
            "cwd": str(self.project),
            "tool_input": {"command": "git push origin main"},
        }))
        self.assertEqual(json.loads(retry.stdout), {})

        # 3. 解析 Claude JSONL 日志 80% 触发交接提醒，并生成 Claude-XXXX 编号
        log_file = Path(self.tmp.name) / ".claude" / "projects" / "demo" / "s1.jsonl"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "type": "assistant",
            "message": {
                "model": "claude-sonnet-4-6",
                "usage": {
                    "input_tokens": 120000,
                    "cache_creation_input_tokens": 20000,
                    "cache_read_input_tokens": 25000,
                    "output_tokens": 5000,
                },
            },
        }
        log_file.write_text(json.dumps(row) + "\n", encoding="utf8")
        stop = run([".agents/scripts/context_hook.py"], cwd=self.project, stdin=json.dumps({
            "hook_event_name": "Stop",
            "session_id": "claude-s1",
            "permission_mode": "default",
            "transcript_path": str(log_file),
        }))
        s_out = json.loads(stop.stdout)
        self.assertEqual(s_out["decision"], "block")
        self.assertIn("85%", s_out["reason"])
        self.assertRegex(s_out["reason"], r"Claude-\d{4}\.md")


class V81FullStackAndUxTest(V8Base):
    def test_snapshot_mounts_local_deps_safely_without_mutating_origin(self):
        self.fixture_baseline(with_test=False)
        # 在原项目放置被 .gitignore 忽略的本地依赖目录（node_modules 与 .venv）
        nm = self.write("2-代码区/demo-project/node_modules/fake-pkg/index.txt", "PKG_OK")
        venv = self.write("2-代码区/demo-project/.venv/marker.txt", "VENV_OK")
        self.write("2-代码区/demo-project/src/calc.py", "def add(a, b):\n    return a + b\n")
        test_file = "2-代码区/demo-project/tests/test_deps.py"
        self.write(test_file, (
            "from pathlib import Path\n"
            "base = Path(__file__).resolve().parents[1]\n"
            "assert (base / 'node_modules/fake-pkg/index.txt').read_text('utf8') == 'PKG_OK'\n"
            "assert (base / '.venv/marker.txt').read_text('utf8') == 'VENV_OK'\n"
        ))
        self.fixture_config(check_cmd=f'"{sys.executable}" -B {test_file}')
        self.fixture_git("add", ".agents/project.json", "2-代码区/demo-project/src/calc.py", test_file)
        self.fixture_git("commit", "--no-verify", "-qm", "baseline with deps")
        self.assertFalse(self.fixture_git("ls-files", "2-代码区/demo-project/node_modules").stdout.strip())

        key = self.new_card(title="依赖挂载实测")
        self.write("2-代码区/demo-project/src/calc.py", "def add(a, b):\n    return a + b + 0\n")
        self.fixture_git("add", "2-代码区/demo-project/src/calc.py")
        res = self.fixture_finish(key, "暂存快照成功读取node_modules与.venv依赖并全通")
        self.assertIn("项目快查通过（暂存快照）", res.stdout)
        self.fixture_commit(key)
        # 校验原项目本地依赖完好无损
        self.assertEqual(nm.read_text("utf8"), "PKG_OK")
        self.assertEqual(venv.read_text("utf8"), "VENV_OK")

    def test_rename_and_doc_delete_not_false_high_risk_while_prod_delete_is(self):
        self.fixture_baseline()
        self.write("2-代码区/demo-project/docs/old-note.md", "# 旧文档\n")
        self.write("2-代码区/demo-project/src/helper.py", "def helper():\n    return 1\n")
        self.fixture_git("add", "2-代码区/demo-project/docs/old-note.md", "2-代码区/demo-project/src/helper.py")
        self.fixture_git("commit", "--no-verify", "-qm", "add doc and helper")

        # 1. 普通文件改名 + 删文档 -> 保持低风险，不再误杀为高风险
        key1 = self.new_card(title="整理文档与重命名")
        self.fixture_git("mv", "2-代码区/demo-project/src/helper.py", "2-代码区/demo-project/src/utils_helper.py")
        self.fixture_git("rm", "-q", "2-代码区/demo-project/docs/old-note.md")
        r1 = self.fixture_finish(key1, "改名与清理旧文档后单测全通")
        self.assertNotIn("提高为高", r1.stdout)
        self.assertIn("状态：待验收", self.card_path(key1).read_text("utf8"))
        self.fixture_commit(key1)
        self.fixture_archive(key1)
        self.fixture_git("add", "-A", "1-中文记忆库")
        self.fixture_git("commit", "-qm", f"chore: [{key1}] 归档整理任务")

        # 2. 删除生产代码 -> 依然强制高风险
        key2 = self.new_card(title="移除旧逻辑文件")
        self.fixture_git("rm", "-q", "2-代码区/demo-project/src/utils_helper.py")
        r2 = self.fixture_finish(key2, "删除旧逻辑文件后回归测试通过")
        self.assertIn("提高为高", r2.stdout)
        self.assertIn("状态：待审核", self.card_path(key2).read_text("utf8"))

    def test_archive_commit_skips_quick_check_and_staged_collapses_warnings(self):
        self.fixture_baseline(with_test=False)
        counter = Path(self.tmp.name) / "quick_runs.txt"
        self.write(self.fixture_source, "def total():\n    return 1\n")
        self.write(self.fixture_test, (
            f"from pathlib import Path\n"
            f"p = Path({str(counter)!r})\n"
            f"p.write_text(str(int(p.read_text()) + 1 if p.exists() else 1))\n"
        ))
        self.fixture_config(check_cmd=f'"{sys.executable}" -B {self.fixture_test}')
        self.fixture_git("add", ".")
        self.fixture_git("commit", "--no-verify", "-qm", "baseline with counter")

        key = self.new_card(title="验证归档不重跑快查")
        self.fixture_change(2)
        self.fixture_finish(key, "运行计数测试并验证返回值正确")
        self.assertEqual(int(counter.read_text()), 1)
        self.fixture_commit(key)
        self.assertEqual(int(counter.read_text()), 2)

        # 纯归档任务单提交不应再触发 check_cmd
        self.fixture_archive(key)
        self.fixture_git("add", "-A", "1-中文记忆库")
        archive_commit = self.fixture_git("commit", "-m", f"chore: [{key}] 确认验收归档")
        self.assertEqual(archive_commit.returncode, 0, archive_commit.stdout + archive_commit.stderr)
        self.assertEqual(int(counter.read_text()), 2)

    def test_no_dead_templates_in_business_project_and_upgrade_cleans_legacy_templates(self):
        # 1. init 创建的新项目不包含 .agents/templates
        self.assertFalse((self.project / ".agents/templates").exists())
        # 2. 复制母版 bootstrap 初始化后也不留 .agents/templates
        with tempfile.TemporaryDirectory() as tmp:
            copy_dir = Path(tmp) / "干净项目"
            shutil.copytree(ROOT / "V8.1-母版", copy_dir)
            self.assertTrue((copy_dir / ".agents/templates").is_dir())
            boot = run([".agents/scripts/bootstrap.py", "--slug", "clean-app", "--template", "python-tool",
                        "--goal", "验证清理模板"], cwd=copy_dir)
            self.assertEqual(boot.returncode, 0, boot.stdout + boot.stderr)
            self.assertFalse((copy_dir / ".agents/templates").exists())
            self.assertTrue((copy_dir / ".claude/settings.json").is_file())
            self.assertTrue((copy_dir / "CLAUDE.md").is_file())

        # 3. 模拟旧 V8.0.1 项目里带着未修改的 .agents/templates，升级 V8.1 时自动清理
        legacy_tpl = self.project / ".agents/templates/web-static/index.html"
        legacy_tpl.parent.mkdir(parents=True, exist_ok=True)
        legacy_tpl.write_text("legacy\n", encoding="utf8")
        import hashlib
        manifest_path = self.project / ".agents/manifest.json"
        manifest = json.loads(manifest_path.read_text("utf8"))
        manifest["version"] = "8.0.1"
        manifest["files"][".agents/templates/web-static/index.html"] = hashlib.sha256(legacy_tpl.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
        up = run([INSTALL, "upgrade", self.project], cwd=ROOT)
        self.assertEqual(up.returncode, 0, up.stdout + up.stderr)
        self.assertFalse((self.project / ".agents/templates").exists())
