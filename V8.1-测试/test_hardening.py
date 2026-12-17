"""V8.0 加固特性回归测试：缓存防绕过、事前高危拦截、受保护路径、交接互通、JS/Vue嵌套、基线与定位。"""

import json
import re
import unittest
from pathlib import Path

from test_context_hook import HookFixture, expected_handoff_rel
from testlib import ENV, INSTALL, ROOT, V8Base, raw_run, run


class TestSecurityAndCacheGates(V8Base):
    def test_staged_env_not_bypassed_by_warm_cache(self):
        self.write("2-代码区/demo-project/app.py", "def ok():\n    return 1\n")
        raw_run(["git", "init", "-q"], cwd=self.project, env=ENV)
        raw_run(["git", "add", "-A"], cwd=self.project, env=ENV)
        warm = self.check()
        self.assertEqual(warm.returncode, 0, warm.stdout)
        self.assertTrue((self.project / ".agents/check-cache.json").is_file())
        self.write(".env", "DB_PASS=topsecret123\n")
        self.write("3-测试数据区/sample.txt", 'api_token = "secret_token_999"\n')
        raw_run(["git", "add", "-f", ".env", "3-测试数据区/sample.txt"], cwd=self.project, env=ENV)
        staged = self.check("--staged")
        self.assertEqual(staged.returncode, 1, "热缓存下暂存 .env 或测试区口令必须被拦截")
        self.assertIn(".env", staged.stdout)
        self.assertIn("3-测试数据区/sample.txt", staged.stdout)

    def test_full_check_catches_outside_secret_and_staged_blocks_cached_core_rm(self):
        self.write("2-代码区/demo-project/app.py", "def ok():\n    return 1\n")
        raw_run(["git", "init", "-q"], cwd=self.project, env=ENV)
        self.write("3-测试数据区/leak.txt", 'api_token = "secret_token_999"\n')
        full_blocked = self.check()
        self.assertEqual(full_blocked.returncode, 1, "全量检查与 finish 必须同口径拦截测试数据区密钥")
        self.assertIn("3-测试数据区/leak.txt", full_blocked.stdout)
        (self.project / "3-测试数据区/leak.txt").unlink()
        self.write(".env", "LOCAL_ONLY=supersecret123\n")
        self.assertEqual(self.check().returncode, 0, "根目录本地未暂存 .env 不应误拦日常全量检查")
        key = self.new_card(("初始化仓库",))
        raw_run(["git", "config", "user.email", "t@e.com"], cwd=self.project, env=ENV)
        raw_run(["git", "config", "user.name", "tester"], cwd=self.project, env=ENV)
        raw_run(["git", "add", "AGENTS.md", "2-代码区/demo-project/app.py"], cwd=self.project, env=ENV)
        raw_run(["git", "commit", "-q", "-m", f"chore: [{key}] 初始化"], cwd=self.project, env=ENV)
        self.assertEqual(self.check().returncode, 0)
        raw_run(["git", "rm", "-q", "--cached", "AGENTS.md"], cwd=self.project, env=ENV)
        rm_staged = self.check("--staged")
        self.assertEqual(rm_staged.returncode, 1, "git rm --cached 删除核心文件不得借热缓存绕过")
        self.assertIn("AGENTS.md", rm_staged.stdout)

    def test_protected_merge_and_unprotected_staged_finish(self):
        protected = "2-代码区/demo-project/src/billing/charge.py"
        self.fixture_config(protected_paths=[protected])
        self.fixture_baseline()
        key = self.new_card(("按钮文案正确",))
        self.fixture_change()
        (self.project / ".git/MERGE_HEAD").write_text("0" * 40 + "\n", "utf8")
        msg = self.write(".git/merge_msg.txt", "Merge branch 'feat-ui'\n")
        self.assertNotEqual(self.check("--message", msg).returncode, 0)
        (self.project / ".git/MERGE_HEAD").unlink()
        self.write(protected, "def charge():\n    return 1\n")
        self.assertIn("未暂存", self.ledger("finish", key, "运行页面相关验证").stdout)
        (self.project / protected).unlink()
        self.fixture_finish(key, "运行计算入口核对返回值")
        self.fixture_stage_card(key)
        self.assertEqual(self.check("--staged").returncode, 0)
        self.write(protected, "def charge():\n    return 1\n")
        self.fixture_git("add", protected)
        self.assertNotEqual(self.check("--staged").returncode, 0)

    def test_protected_paths_require_high_risk_card(self):
        raw_run(["git", "init", "-q"], cwd=self.project, env=ENV)
        card_path = self.project / ".agents/project.json"
        cfg = json.loads(card_path.read_text("utf-8"))
        cfg["protected_paths"] = ["2-代码区/demo-project/src/billing"]
        card_path.write_text(json.dumps(cfg, ensure_ascii=False), "utf-8")
        self.write("2-代码区/demo-project/src/billing/charge.py", "def charge():\n    return 100\n")
        blocked = self.check()
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("受保护路径", blocked.stdout)
        key = self.new_card(("计费金额准确",))
        still_blocked = self.check()
        self.assertEqual(still_blocked.returncode, 1, "低风险单不允许直接放行受保护路径")
        self.assertEqual(self.ledger("risk", key, "高").returncode, 0)
        unreviewed = self.check()
        self.assertEqual(unreviewed.returncode, 1, "仅提高风险不得放行未复审版本")
        self.assertIn("受保护路径", unreviewed.stdout)

    def test_weak_evidence_rejected_on_acceptance(self):
        self.fixture_baseline()
        key = self.new_card(("导出接口返回 200",))
        self.fixture_change()
        for filler in ("通过", "已完成", "ok"):
            refused = self.ledger("finish", key, filler)
            self.assertNotEqual(refused.returncode, 0, filler)
            self.assertIn("太敷衍", refused.stdout)
        self.fixture_finish(key, "运行真实计算入口并核对返回结果")

class TestCodeRulesBaselineAndLocate(V8Base):
    def test_js_and_vue_nesting_and_bare_except(self):
        clean_js = (
            "export function check(a, b, list) {\n"
            "  if (a) return 1\n"
            "  const cfg = { x: 1, y: { z: 2 } }\n"
            "  if (a > 1) {\n"
            "    return list.map(item => {\n"
            "      if (item.ok) {\n"
            "        for (const k of item.keys) {\n"
            "          if (k) { return k }\n"
            "        }\n"
            "      }\n"
            "      return null\n"
            "    })\n"
            "  } else if (b > 1) {\n"
            "    return cfg.x\n"
            "  } else {\n"
            "    return 0\n"
            "  }\n"
            "}\n"
        )
        self.write("2-代码区/demo-project/web/clean.js", clean_js)
        self.assertEqual(self.check().returncode, 0, self.check().stdout)
        deep_vue = (
            "<template><div>ok</div></template>\n<script>\n"
            "export function bad(a, b, c, d) {\n"
            "  if (a) {\n    for (const x of b) {\n      if (c) {\n        if (d) { return x }\n"
            "      }\n    }\n  }\n}\n</script>\n"
        )
        self.write("2-代码区/demo-project/web/BadComp.vue", deep_vue)
        self.write("2-代码区/demo-project/src/swallow.py",
                   "def run():\n    try:\n        work()\n    except:\n        pass\n")
        failed = self.check()
        self.assertEqual(failed.returncode, 1)
        self.assertIn("BadComp.vue", failed.stdout)
        self.assertIn("嵌套 4 层", failed.stdout)
        self.assertIn("禁止裸 except: pass", failed.stdout)

    def test_ts_and_js_param_destructuring_no_false_positive_and_locate_span(self):
        ts_code = (
            "export function outer(flag: boolean) {\n"
            "  if (flag) {\n"
            "    function renderCard({ title, meta = { a: 1 } }: Props): { ok: boolean } {\n"
            "      if (title) {\n"
            "        for (const k of [1, 2]) {\n"
            "          if (k > 0) { return { ok: true } }\n"
            "        }\n"
            "      }\n"
            "      return { ok: false }\n"
            "    }\n"
            "    return renderCard({ title: 'hi' })\n"
            "  }\n"
            "  return { ok: false }\n"
            "}\n"
        )
        self.write("2-代码区/demo-project/web/card.ts", ts_code)
        res = self.check()
        self.assertEqual(res.returncode, 0, res.stdout)
        key = self.new_card(("核对 renderCard 渲染",))
        loc = run([".agents/scripts/locate.py", "renderCard"], cwd=self.project)
        self.assertEqual(loc.returncode, 0)
        self.assertIn("card.ts:3-10", loc.stdout)
        self.assertIn(f"任务单-{key}-测试主题.md", loc.stdout)

    def test_baseline_command_and_locate_and_banned_restore(self):
        deep_py = "def legacy(a, b, c, d):\n    if a:\n        if b:\n            if c:\n                if d:\n                    return 1\n"
        self.write("2-代码区/demo-project/src/legacy_mod.py", deep_py)
        self.assertEqual(self.check().returncode, 1)
        base_res = self.check("--baseline")
        self.assertEqual(base_res.returncode, 0, base_res.stdout)
        self.assertIn("legacy_mod.py", base_res.stdout)
        self.assertEqual(self.check().returncode, 0, self.check().stdout)
        loc = run([".agents/scripts/locate.py", "legacy"], cwd=self.project)
        self.assertEqual(loc.returncode, 0)
        self.assertIn("def legacy", loc.stdout)
        self.assertIn("1-6", loc.stdout)
        self.write("1-中文记忆库/03-已取消与禁止恢复.md", "# 禁恢复\n\n- 已砍掉自动无限重试旧逻辑，严禁恢复\n")
        pending = self.ledger("pending")
        self.assertIn("禁恢复：已砍掉自动无限重试旧逻辑", pending.stdout)

    def test_upgrade_removes_obsolete_untouched_file(self):
        obsolete = ".agents/scripts/old_unused_hook.py"
        obs_path = self.project / obsolete
        obs_path.write_text("# old\n", "utf-8")
        manifest_path = self.project / ".agents/manifest.json"
        manifest = json.loads(manifest_path.read_text("utf-8"))
        import hashlib
        manifest["files"][obsolete] = hashlib.sha256(obs_path.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")
        card_path = self.project / ".agents/project.json"
        card = json.loads(card_path.read_text("utf-8"))
        card["version"] = "0.0.0"
        card["grandfathered"] = {"2-代码区/demo-project/legacy.py": {"max_lines": 520}}
        card_path.write_text(json.dumps(card, ensure_ascii=False, indent=2), "utf-8")
        up = run([INSTALL, "upgrade", self.project], cwd=ROOT)
        self.assertEqual(up.returncode, 0, up.stdout)
        self.assertIn("清理已淘汰旧底座文件", up.stdout)
        self.assertFalse(obs_path.exists())
        upgraded_card = json.loads(card_path.read_text("utf-8"))
        self.assertEqual(upgraded_card["version"], (ROOT / "V8.1-母版/VERSION").read_text("utf8").strip())
        self.assertIn("2-代码区/demo-project/legacy.py", upgraded_card["grandfathered"])


class TestPreToolUseAndHandoffBridge(HookFixture, unittest.TestCase):
    def agy_pre_tool_cmd(self):
        cfg = json.loads((self.root / ".agents/hooks.json").read_text("utf8"))
        return cfg["v8-context"]["PreToolUse"][0]["hooks"][0]["command"]

    def run_pre_tool(self, command_line):
        payload = {
            "conversationId": "guard-test",
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "run_command", "args": {"CommandLine": command_line}},
        }
        out, _ = self.run_shell_hook(self.agy_pre_tool_cmd(), payload, self.root / ".agents")
        return out

    def test_pre_tool_use_blocks_bypass_and_asks_on_danger(self):
        for bypass in (
            'git commit --no-verify -m "skip"',
            'git -c core.hooksPath=/tmp commit -m "skip"',
            'git \\\ncommit -n -m "skip"',
            'git push --no-verify origin main',
        ):
            self.assertEqual(self.run_pre_tool(bypass)["decision"], "deny", bypass)
        for danger in (
            "git push origin main",
            "git push -n origin main",
            "git reset --hard HEAD~1",
            "Remove-Item -Recurse -Force build",
            "rm -r -f dist",
            "ri -r build",
        ):
            res = self.run_pre_tool(danger)
            self.assertEqual(res["decision"], "force_ask", danger)
        for safe in (
            "pytest -q",
            'git commit -m "fix: [20261215-01] 修复 -n 与 --no-verify 参数说明"',
        ):
            self.assertEqual(self.run_pre_tool(safe)["decision"], "ask", safe)

    def test_agy_compaction_without_precompact_still_requests_handoff(self):
        sid = "agy-auto-compact"
        rel = expected_handoff_rel("antigravity", sid)
        hi_log = self.write_agy_log("agy_hi.jsonl", "gpt-5.4", 170000, 0, 2000)
        first = self.run_agy("PreInvocation", {"conversationId": sid, "invocationNum": 0, "transcriptPath": hi_log})
        self.assertIn("injectSteps", first)
        low_log = self.write_agy_log("agy_low.jsonl", "gpt-5.4", 28000, 0, 1000)
        after_drop = self.run_agy("Stop", {"conversationId": sid, "terminationReason": "NO_TOOL_CALL",
                                           "transcriptPath": low_log})
        self.assertEqual(after_drop.get("decision"), "continue", "无 PreCompact 客户端压缩后未写交接必须追补提醒")
        self.assertIn("压缩后补交接提示", after_drop.get("reason", ""))
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text("# 压缩后补齐交接\n- 已核对现场\n", "utf8")
        self.assertEqual(self.run_agy("Stop", {"conversationId": sid, "terminationReason": "NO_TOOL_CALL",
                                               "transcriptPath": low_log}), {})

    def test_ledger_pause_satisfies_80_percent_hook_without_breaking_other_session(self):
        out = self.run_ledger("new", "支付对账", "--goal", "账单一致")
        key = re.search(r"已建单 (\d{8}-\d{2})", out).group(1)
        log_a = self.write_codex_log("bridge_a.jsonl", [220000])
        log_b = self.write_codex_log("bridge_b.jsonl", [225000])
        first_a = self.run_codex("Stop", {"session_id": "sess-a", "turn_id": "1", "transcript_path": log_a})
        first_b = self.run_codex("Stop", {"session_id": "sess-b", "turn_id": "1", "transcript_path": log_b})
        self.assertEqual(first_a["decision"], "block")
        self.assertEqual(first_b["decision"], "block")
        rel_b = expected_handoff_rel("codex", "sess-b")
        (self.root / rel_b).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel_b).write_text("# 会话B专属交接\n- B已写完\n", "utf8")
        still_a = self.run_codex("Stop", {"session_id": "sess-a", "turn_id": "2", "transcript_path": log_a})
        self.assertEqual(still_a["decision"], "block", "另一并发会话写专属交接不得误消本会话提醒")
        self.run_ledger("pause", key, "对账逻辑已核完")
        cleared_a = self.run_codex("Stop", {"session_id": "sess-a", "turn_id": "3", "transcript_path": log_a})
        self.assertEqual(cleared_a, {}, "运行 ledger.py pause 后本会话 80% 提醒应自动识别为已交接")


if __name__ == "__main__":
    unittest.main()
