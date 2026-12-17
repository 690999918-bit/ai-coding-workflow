"""日常流程、续接、版本核对和一次授权的回归测试。"""

import json
import re
import sys
import unittest

from test_context_hook import HookFixture
from testlib import V8Base, raw_run, run


class WorkflowTest(V8Base):
    def test_finish_once_and_resume(self):
        self.fixture_baseline()
        key = self.new_card(("筛选正确", "刷新后保留"))
        self.fixture_change()
        before = self.ledger("resume", key).stdout
        for evidence in [("未填",), ("通过", "刷新后仍是两行")]:
            self.assertNotEqual(self.ledger("finish", key, *evidence).returncode, 0)
            self.assertEqual(self.ledger("resume", key).stdout, before)
        args = ("finish", key, "页面筛选后只剩两行", "刷新后仍是两行")
        path = self.write(self.fixture_source, "x = 1\n" * 501)
        self.fixture_git("add", str(path.relative_to(self.project)))
        self.assertIn("行数", self.ledger(*args).stdout)
        self.assertEqual(self.ledger("resume", key).stdout, before)
        path.write_text("def total():\n    return 2\n", "utf8")
        self.fixture_git("add", str(path.relative_to(self.project)))
        result = self.ledger(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("待验收", result.stdout)
        saved = self.ledger("resume", key).stdout
        self.assertIn("刷新后仍是两行", saved)
        self.assertNotIn("下一步：先查影响", saved)
        self.assertNotEqual(self.ledger(*args).returncode, 0)

    def test_brief_keeps_latest_and_full_constraints(self):
        key = self.new_card()
        self.ledger("progress", key, "已核对接口三列", "--next", "核前端")
        self.write("1-中文记忆库/03-已取消与禁止恢复.md", "- 已失效（旧）\n" +
                   "".join(f"- 禁止恢复第{i}项\n" for i in range(10)))
        self.write("1-中文记忆库/02-当前有效业务规则.md", "- 金额按分录入\n")
        self.assertIn("禁止恢复第9项", self.ledger("pending").stdout)
        out = self.ledger("pending", "--brief").stdout
        for word in ("核前端", "已核对接口三列", "金额按分录入", "禁止恢复第9项"):
            self.assertIn(word, out)
        self.assertNotIn("已失效", out)
        for i in range(7):
            self.ledger("new", f"追加任务{i}", "--goal", "可核对")
        brief = self.ledger("pending", "--brief").stdout
        self.assertIn("另有", brief)
        self.assertIn("追加任务6", brief)
        self.assertIn(key, self.ledger("pending").stdout)

    def test_quick_failure_keeps_task_editable(self):
        self.fixture_baseline()
        key = self.new_card()
        before = self.ledger("resume", key).stdout
        self.fixture_change(0)
        result = self.ledger("finish", key, "导出结果符合两行样例")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("项目快查未通过", result.stdout)
        self.assertEqual(self.ledger("resume", key).stdout, before)

    def test_parallel_creation_keeps_distinct_goals(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as workers:
            keys = list(workers.map(lambda i: self.new_card((f"样例{i}",), title=f"模块{i}-并发改动"), range(4)))
        self.assertEqual(len(set(keys)), 4)
        for i, key in enumerate(keys):
            self.assertIn(f"样例{i}", self.ledger("resume", key).stdout)

    def test_locate_calls_and_tests(self):
        self.write("2-代码区/demo-project/src/price.py", "def total_fee():\n    return 1\n")
        self.write("2-代码区/demo-project/web/cart.js", "const fee = total_fee();\n")
        self.write("2-代码区/demo-project/tests/test_cart.py", "assert total_fee() == 1\n")
        result = run([".agents/scripts/locate.py", "total_fee"], cwd=self.project)
        for word in ("price.py:1-2", "cart.js:1", "test_cart.py:1"):
            self.assertIn(word, result.stdout)
        self.assertEqual(result.stdout.count("price.py:"), 1)


class VersionTest(V8Base):
    rel = "2-代码区/demo-project/src/billing/charge.py"

    def git(self, *args):
        res = raw_run(["git", *args], cwd=self.project)
        self.assertEqual(res.returncode, 0, res.stderr)

    def setUp(self):
        super().setUp()
        self.git("init", "-q")

    def test_index_cannot_reuse_worktree_pass(self):
        self.fixture_baseline()
        key = self.new_card()
        self.fixture_change()
        self.assertEqual(self.check().returncode, 0)
        self.write(self.fixture_source, "x = 1\n" * 501)
        self.fixture_git("add", self.fixture_source)
        self.write(self.fixture_source, "def total():\n    return 2\n")
        result = self.check("--staged")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("行数", result.stdout)
        self.fixture_git("add", self.fixture_source)
        self.fixture_finish(key, "运行真实计算入口核对返回值")
        self.fixture_stage_card(key)
        self.write(self.fixture_source, "x = 1\n" * 502)
        self.assertNotEqual(self.check("--staged").returncode, 0)
        self.write(self.fixture_source, "def total():\n    return 2\n")
        self.assertEqual(self.check("--staged").returncode, 0)

    def test_protected_review_matches_commit_and_content(self):
        self.fixture_config(protected_paths=[self.rel])
        self.fixture_baseline()
        key = self.new_card(("扣款一次",))
        other = self.new_card(("导出成功",))
        self.write(self.rel, "x = 1\n")
        self.fixture_git("add", self.rel)
        self.assertNotEqual(self.check("--staged").returncode, 0)
        done = self.fixture_finish(key, "模拟重复回调两次，只扣一次")
        self.assertIn("待审核", done.stdout)
        self.assertNotEqual(self.check("--staged").returncode, 0)
        self.fixture_review(key)
        self.fixture_stage_card(key)
        self.assertEqual(self.check("--staged").returncode, 0)
        msg = self.write(".git/message.txt", f"fix: [{other}] 修复计费")
        self.assertNotEqual(self.check("--message", msg).returncode, 0)
        msg.write_text(f"fix: [{key}] 修复计费", "utf8")
        self.assertEqual(self.check("--message", msg).returncode, 0)
        self.write(self.rel, "x = 2\n")
        self.fixture_git("add", self.rel)
        self.assertNotEqual(self.check("--staged").returncode, 0)

class ApprovalTest(HookFixture, unittest.TestCase):
    def command(self, cmd, session="a", cwd=None):
        return self.run_codex("PreToolUse", {"session_id": session, "tool_name": "Bash",
                                            "tool_input": {"command": cmd}, "cwd": str(cwd or self.root)})

    def test_unassigned_pause_cannot_clear_two_handoffs(self):
        log = self.write_codex_log("pair.jsonl", [220000])
        key = re.search(r"已建单 (\d+-\d+)", self.run_ledger("new", "核查导出")).group(1)
        for sid in ("one", "two"):
            data = {"session_id": sid, "turn_id": "1", "transcript_path": log}
            self.assertEqual(self.run_codex("Stop", data)["decision"], "block")
        self.run_ledger("pause", key, "两会话无法判定归属")
        for sid in ("one", "two"):
            data = {"session_id": sid, "turn_id": "2", "transcript_path": log}
            self.assertEqual(self.run_codex("Stop", data).get("decision"), "block")

    def test_approval_is_exact_and_single_use(self):
        self.assertEqual(self.command("git status"), {})
        self.assertEqual(self.command("git commit --no-verify")["hookSpecificOutput"]["permissionDecision"], "deny")
        cmd = "git push origin main"
        deny = self.command(cmd)["hookSpecificOutput"]
        self.assertEqual(deny["permissionDecision"], "deny")
        prompt = re.search(r"确认执行 [0-9a-f]+", deny["permissionDecisionReason"]).group()
        self.run_codex("UserPromptSubmit", {"session_id": "b", "prompt": prompt})
        denied = self.command(cmd)["hookSpecificOutput"]
        prompt = re.search(r"确认执行 [0-9a-f]+", denied["permissionDecisionReason"]).group()
        self.run_codex("UserPromptSubmit", {"session_id": "a", "prompt": prompt})
        self.assertTrue(self.command(cmd, session="b"))
        self.assertEqual(self.command(cmd), {})
        self.assertTrue(self.command(cmd))
        self.run_codex("UserPromptSubmit", {"session_id": "a", "prompt": prompt})
        self.assertTrue(self.command(cmd))

    def test_expired_code_and_new_user_message_cancel_permission(self):
        cmd = "git push origin main"
        reason = self.command(cmd)["hookSpecificOutput"]["permissionDecisionReason"]
        prompt = re.search(r"确认执行 [0-9a-f]+", reason).group()
        pending = next((self.memory / "会话交接/.确认").glob("*/*.pending"))
        pending.rename(pending.with_name("1-" + pending.name.split("-", 1)[1]))
        self.run_codex("UserPromptSubmit", {"session_id": "a", "prompt": prompt})
        reason = self.command(cmd)["hookSpecificOutput"]["permissionDecisionReason"]
        prompt = re.search(r"确认执行 [0-9a-f]+", reason).group()
        self.run_codex("UserPromptSubmit", {"session_id": "a", "prompt": prompt})
        self.run_codex("UserPromptSubmit", {"session_id": "a", "prompt": "先停一下"})
        self.assertTrue(self.command(cmd))

    def test_wrong_path_command_or_prompt_never_authorizes(self):
        cmd = "git push origin main"
        for other, cwd, suffix in [(cmd, self.memory, ""), ("git push origin dev", self.root, ""),
                                   (cmd, self.root, " 先别动")]:
            deny = self.command(cmd)["hookSpecificOutput"]
            prompt = re.search(r"确认执行 [0-9a-f]+", deny["permissionDecisionReason"]).group()
            self.run_codex("UserPromptSubmit", {"session_id": "a", "prompt": prompt + suffix})
            self.assertTrue(self.command(other, cwd=cwd))
