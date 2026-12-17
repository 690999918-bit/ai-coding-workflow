"""V8.0 底座自测：安装、任务单、检查、钩子、升级、漏洞回归。"""

import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from testlib import ENV, INSTALL, ROOT, V8Base, raw_run, run


class TestInstallAndDocs(V8Base):
    def test_init_layout_and_budget(self):
        for rel in ("AGENTS.md", "规则/00-索引.md", "规则/05-复审与多AI.md",
                    "规则/06-代码规范.md", "1-中文记忆库/00-项目总览与代码地图.md",
                    "1-中文记忆库/05-公共字段库.md", "1-中文记忆库/06-待办想法池.md",
                    ".agents/project.json",
                    ".agents/manifest.json", ".codex/hooks.json", ".agents/hooks.json",
                    ".editorconfig", ".gitattributes"):
            self.assertTrue((self.project / rel).is_file(), rel)
            self.assertNotIn(b"\r\n", (self.project / rel).read_bytes(), f"{rel} 须使用 LF 换行")
        card = json.loads((self.project / ".agents/project.json").read_text("utf-8"))
        version = (ROOT / "V8.1-母版/VERSION").read_text("utf8").strip()
        self.assertEqual((card["name"], card["slug"], card["version"]), ("演示项目", "demo-project", version))
        hooks = json.loads((self.project / ".codex/hooks.json").read_text("utf-8"))
        self.assertIn("PreCompact", hooks["hooks"])
        self.assertLessEqual((self.project / "AGENTS.md").stat().st_size, 6144)
        for topic in (self.project / "规则").glob("*.md"):
            self.assertLessEqual(topic.stat().st_size, 4096, topic.name)

    def test_fresh_project_passes_check(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("检查通过", result.stdout)

    def test_dead_link_flagged(self):
        self.write("规则/01-开工与任务单.md", (self.project / "规则/01-开工与任务单.md").read_text("utf-8") + "\n见[旧文档](./没有这个文件.md)\n")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("死链", result.stdout)

    def test_entry_over_budget_flagged(self):
        self.write("AGENTS.md", (self.project / "AGENTS.md").read_text("utf-8") + "补充说明" * 1500)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("超上限", result.stdout)

    def test_duplicate_rule_flagged(self):
        line = "- 线上文件改动前必须备份到站点目录之外，这条用来测试重复体检"
        for name in ("01-项目底线与避坑记录.md", "02-当前有效业务规则.md"):
            self.write(f"1-中文记忆库/{name}", (self.project / f"1-中文记忆库/{name}").read_text("utf-8") + "\n" + line + "\n")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("规则体检", result.stdout)


class TestLedger(V8Base):
    def test_new_pending_resume(self):
        key = self.new_card(("报表页能导出 CSV", "刷新后列设置仍生效"))
        pending = self.ledger("pending")
        self.assertIn("测试主题", pending.stdout)
        self.assertIn(key, pending.stdout)
        resume = self.ledger("resume", key)
        for word in ("目标与验收", "报表页能导出 CSV", "下一步", "旧记录不替代现行授权"):
            self.assertIn(word, resume.stdout)

    def test_acceptance_and_archive_flow(self):
        self.fixture_baseline()
        key = self.new_card(("列表能保存", "刷新后设置保留"))
        self.fixture_change()
        self.assertNotEqual(self.ledger("set", key, "待验收").returncode, 0)
        self.assertEqual(self.ledger("evidence", key, "1", "导出样例 5 行").returncode, 0)
        self.assertEqual(self.ledger("evidence", key, "2", "刷新后设置保留").returncode, 0)
        self.assertNotEqual(self.ledger("set", key, "待验收").returncode, 0)
        self.fixture_finish(key)
        self.fixture_commit(key)
        self.assertNotEqual(self.ledger("archive", key).returncode, 0)
        self.fixture_archive(key)
        self.assertIsNone(self.card_path(key, archived=False))
        archived = self.card_path(key, archived=True)
        self.assertTrue(archived.name.endswith("-测试主题.md"))
        self.assertIn("已归档", archived.read_text("utf8"))
        self.assertIn(key, self.ledger("resume", key).stdout)
        self.assertNotEqual(self.ledger("progress", key, "归档后还想改").returncode, 0)

    def test_topic_in_card_filename_and_legacy_filename_compatible(self):
        self.fixture_baseline()
        key = self.new_card(("列表显示新字段",), title="订单模块修改-增加XXZ")
        self.fixture_change()
        created = self.card_path(key)
        self.assertEqual(created.name, f"任务单-{key}-订单模块修改-增加XXZ.md")
        self.assertEqual(self.ledger("finish", key, "订单列表实测显示 XXZ 字段无误").returncode, 0)
        self.fixture_commit(key)
        self.fixture_archive(key)
        self.assertEqual(self.card_path(key, archived=True).name, f"任务单-{key}-订单模块修改-增加XXZ.md")
        legacy_key = f"{key.split('-')[0]}-02"
        legacy = self.project / f"1-中文记忆库/正在干的活/任务单-{legacy_key}.md"
        legacy.write_text(
            f"# 任务单-{legacy_key}\n\n- 状态：开发中\n- 主题：旧命名兼容\n- 风险：低\n\n"
            "## 目标与验收\n- [ ] 旧单照常识别　证据：\n\n## 范围和限制\n- 只做：兼容\n\n"
            "## 进度和证据\n- 建单\n\n## 下一步\n- 验证\n",
            encoding="utf-8",
            newline="\n",
        )
        self.assertIn("旧命名兼容", self.ledger("resume", legacy_key).stdout)
        next_k = self.new_card(("序号顺延到03",), title="后续新单")
        self.assertTrue(next_k.endswith("-03"), next_k)

    def test_progress_collapses_old_lines(self):
        key = self.new_card()
        for number in range(1, 7):
            self.ledger("progress", key, f"第 {number} 步", "--next", f"做第 {number + 1} 步")
        resume = self.ledger("resume", key).stdout
        self.assertIn("共 7 条，看最近 3 条", resume)
        self.assertNotIn("第 1 步", resume)
        self.assertIn("第 6 步", resume)

    def test_medium_risk_requires_review(self):
        self.fixture_baseline()
        key = self.new_card(("功能可用",), title="中风险改造")
        self.ledger("risk", key, "中")
        self.fixture_change()
        self.assertNotEqual(self.ledger("set", key, "待审核").returncode, 0)
        self.fixture_finish(key, "运行实际计算测试并核对返回值")
        self.assertNotEqual(self.ledger("set", key, "待验收").returncode, 0)
        self.assertNotEqual(self.ledger("review", key, "没有版本的复审").returncode, 0)
        self.fixture_review(key)
        self.fixture_commit(key)
        self.fixture_archive(key)

    def test_risk_judged_by_ai_not_title_keywords(self):
        result = self.ledger("new", "修复支付回调", "--goal", "回调成功入账")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("风险自动判定", result.stdout)
        key = re.search(r"已建单 (\d{8}-\d{2})", result.stdout).group(1)
        self.assertIn("风险：低", self.ledger("resume", key).stdout)
        self.assertEqual(self.ledger("risk", key, "高").returncode, 0)
        self.assertIn("风险：高", self.ledger("resume", key).stdout)

    def test_pause_saves_handoff_from_card(self):
        key = self.new_card(("功能可用",))
        self.ledger("evidence", key, "1", "实测通过")
        result = self.ledger("pause", key, "还没测刷新")
        self.assertEqual(result.returncode, 0, result.stdout)
        files = list((self.project / "1-中文记忆库/会话交接").glob("交接-*.md"))
        self.assertEqual(len(files), 1)
        text = files[0].read_text("utf-8")
        for word in (key, "验收：1/1 条已带证据", "还没测刷新", "约束和禁改", "下一步"):
            self.assertIn(word, text)

    def test_risk_warning_on_sensitive_change(self):
        if not shutil.which("git", path=ENV.get("PATH")):
            self.skipTest("本机没有 git")
        self.fixture_baseline(with_test=False)
        key = self.new_card(("样式统一",))
        self.assertIn("风险：低", self.ledger("resume", key).stdout)
        self.write("2-代码区/demo-project/src/pay_callback.py", "def callback():\n    return 1\n")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("风险提醒", result.stdout)
        self.assertIn("pay_callback.py", result.stdout)
        self.assertIn("强制提高最低风险", result.stdout)

    def test_staged_check_reuses_passed_result(self):
        if not shutil.which("git", path=ENV.get("PATH")):
            self.skipTest("本机没有 git")
        self.write("2-代码区/demo-project/app.py", "def add(a, b):\n    return a + b\n")
        self.fixture_baseline(with_test=False)
        first = self.check()
        self.assertEqual(first.returncode, 0, first.stdout)
        self.assertTrue((self.project / ".agents/check-cache.json").is_file())
        reused = self.check("--staged")
        self.assertEqual(reused.returncode, 0, reused.stdout)
        self.assertIn("沿用上次全量检查结果", reused.stdout)
        self.write("2-代码区/demo-project/long_file.py", "x = 1\n" * 501)
        raw_run(["git", "add", "-A"], cwd=self.project)
        changed = self.check("--staged")
        self.assertEqual(changed.returncode, 1)
        self.assertNotIn("沿用", changed.stdout)
        self.assertIn("行数", changed.stdout)

    def test_grandfathered_file_only_shrinks(self):
        self.write("2-代码区/demo-project/src/legacy.py", "x = 1\n" * 500)
        card = json.loads((self.project / ".agents/project.json").read_text("utf-8"))
        card["grandfathered"] = {"2-代码区/demo-project/src/legacy.py": {"max_lines": 501}}
        (self.project / ".agents/project.json").write_text(json.dumps(card, ensure_ascii=False), "utf-8")
        allowed = self.check()
        self.assertEqual(allowed.returncode, 0, allowed.stdout)
        self.write("2-代码区/demo-project/src/legacy.py", "x = 1\n" * 520)
        blocked = self.check()
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("历史上限 501", blocked.stdout)

    def test_check_runs_project_quick_command(self):
        card_path = self.project / ".agents/project.json"
        card = json.loads(card_path.read_text("utf-8"))
        card["check_cmd"] = f'"{sys.executable}" -c "import sys; sys.exit(1)"'
        card_path.write_text(json.dumps(card, ensure_ascii=False), "utf-8")
        failed = self.check()
        self.assertEqual(failed.returncode, 1)
        self.assertIn("项目快查未通过", failed.stdout)
        card["check_cmd"] = f'"{sys.executable}" -c "import sys; sys.exit(0)"'
        card_path.write_text(json.dumps(card, ensure_ascii=False), "utf-8")
        good = self.check()
        self.assertEqual(good.returncode, 0, good.stdout)
        self.assertIn("项目快查通过", good.stdout)

    def test_review_reject_flow(self):
        self.fixture_baseline()
        key = self.new_card(("功能可用",), title="中风险退回")
        self.ledger("risk", key, "中")
        self.fixture_change()
        self.fixture_finish(key, "运行实际计算入口核对结果")
        self.fixture_review(key, reject=True)
        self.assertIn("开发中", self.ledger("resume", key).stdout)
        self.assertNotEqual(self.ledger("set", key, "待验收").returncode, 0)
        self.fixture_change(3)
        self.fixture_finish(key, "修复后运行实际计算入口")
        self.fixture_review(key)
        self.assertIn("待验收", self.ledger("resume", key).stdout)

    def test_review_requires_pending_status(self):
        key = self.new_card()
        refused = self.ledger("review", key, "还没送审就复审")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("待审核", refused.stdout)

    def test_risk_command_and_resume(self):
        key = self.new_card()
        self.assertEqual(self.ledger("risk", key, "高").returncode, 0)
        resume = self.ledger("resume", key)
        self.assertIn("风险：高", resume.stdout)
        self.assertIn("未复审", resume.stdout)

    def test_handoff_and_hook(self):
        key = self.new_card()
        self.ledger("evidence", key, "1", "已实测导出")
        saved = self.ledger("handoff", "导出模块", "已改导出逻辑并自测；未测项：无；下一步：交验收", "--next", "等验收")
        self.assertEqual(saved.returncode, 0, saved.stdout)
        files = list((self.project / "1-中文记忆库/会话交接").glob("交接-*.md"))
        self.assertEqual(len(files), 1)
        hook = run([".agents/scripts/context_hook.py"], cwd=self.project,
                   stdin='{"session_id":"abc","hook_event_name":"SessionStart"}')
        payload = json.loads(hook.stdout)
        text = payload["hookSpecificOutput"]["additionalContext"]
        self.assertIn("V8.1 开工简报", text)
        self.assertIn("演示项目", text)
        self.assertIn("导出模块", text)
        hook2 = run([".agents/scripts/context_hook.py"], cwd=self.project, stdin='{"conversationId":"c1","hookEventName":"SessionStart"}')
        self.assertIn("injectSteps", json.loads(hook2.stdout))
        hook4 = run([".agents/scripts/context_hook.py"], cwd=self.project,
                    stdin='{"session_id":"abc","hook_event_name":"PreCompact"}')
        self.assertEqual(json.loads(hook4.stdout), {})
        hook5 = run([".agents/scripts/context_hook.py"], cwd=self.project,
                    stdin='{"session_id":"abc","source":"compact","hook_event_name":"SessionStart"}')
        compact_text = json.loads(hook5.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("补交接提示", compact_text)
        self.assertIn("context_hook", str(list((self.project / ".agents/scripts").glob("context_hook.py"))))

    def test_context_80_percent_reminder(self):
        transcript = self.write(
            "fake_transcript.jsonl",
            '{"type":"event_msg","payload":{"type":"token_count","info":{"last_token_usage":{"total_tokens":210000},"model_context_window":258400}}}\n',
        )
        payload = json.dumps({"session_id": "sess80", "hook_event_name": "PostToolUse",
                              "turn_id": "t1", "transcript_path": str(transcript)})
        first = run([".agents/scripts/context_hook.py"], cwd=self.project, stdin=payload)
        data = json.loads(first.stdout)
        reminder = data["hookSpecificOutput"]["additionalContext"]
        self.assertIn("上下文已达", reminder)
        self.assertIn("80%", reminder.replace("80%", "80%"))
        self.assertIn("1-中文记忆库/会话交接/", reminder)
        again = run([".agents/scripts/context_hook.py"], cwd=self.project, stdin=payload)
        self.assertEqual(json.loads(again.stdout), {})


class TestCodeChecks(V8Base):
    def test_long_file_flagged(self):
        self.write("2-代码区/demo/long_file.py", "x = 1\n" * 501)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("行数", result.stdout)

    def test_deep_nesting_flagged(self):
        code = "def work():\n    if a:\n        if b:\n            if c:\n                if d:\n                    return 1\n    return 0\n"
        self.write("2-代码区/demo/deep.py", code)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("嵌套", result.stdout)

    def test_bad_names_and_flat_file_flagged(self):
        self.write("2-代码区/demo/BadName.js", "console.log(1);\n")
        self.write("2-代码区/demo/helper_old.py", "x = 1\n")
        self.write("2-代码区/flat.py", "x = 1\n")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("BadName.js", result.stdout)
        self.assertIn("_old", result.stdout)
        self.assertIn("2-代码区 根目录不放文件", result.stdout)

    def test_secrets_and_banned_words_flagged(self):
        self.write("2-代码区/demo/config.py", 'password = "supersecret123"\n')
        self.write("2-代码区/demo/.env", "KEY=abc\n")
        card = json.loads((self.project / ".agents/project.json").read_text("utf-8"))
        card["banned_words"] = ["内部代号XYZ"]
        (self.project / ".agents/project.json").write_text(json.dumps(card, ensure_ascii=False), "utf-8")
        self.write("2-代码区/demo/说明.txt", "这里写了内部代号XYZ")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("凭据", result.stdout)
        self.assertIn("敏感词", result.stdout)

    def test_clean_code_passes(self):
        self.write("2-代码区/demo-project/app.py", "def add(a, b):\n    return a + b\n")
        self.assertEqual(self.check().returncode, 0, self.check().stdout)
        self.write("2-代码区/demo-project/loose.js", "export const x = 1;\n")
        loose = self.check()
        self.assertEqual(loose.returncode, 1)
        self.assertIn("别把文件直接堆在工程根目录", loose.stdout)

    def test_task_card_status_checked(self):
        key = self.new_card()
        path = self.card_path(key)
        path.write_text(path.read_text("utf-8").replace("- 状态：开发中", "- 状态：待验收"), "utf-8")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("任务单", result.stdout)


class TestMessageAndGit(V8Base):
    def test_commit_message_rules(self):
        key = self.new_card()
        good = self.write("msg.txt", f"fix: [{key}] 修复导出失败\n")
        self.assertEqual(self.check("--message", good).returncode, 0)
        bad = self.write("msg2.txt", "修复导出失败\n")
        self.assertEqual(self.check("--message", bad).returncode, 1)
        wrong = self.write("msg3.txt", "fix: [20200101-09] 修复导出失败\n")
        self.assertEqual(self.check("--message", wrong).returncode, 1)

    def test_git_hooks_block_bad_commit(self):
        self.fixture_baseline()
        key = self.new_card()
        self.fixture_change()
        self.fixture_finish(key, "真实计算脚本核对返回值")
        self.fixture_commit(key)
        other = self.new_card(title="超长文件")
        self.write("2-代码区/demo-project/long_file.py", "x = 1\n" * 501)
        self.fixture_git("add", "2-代码区/demo-project/long_file.py")
        self.fixture_stage_card(other)
        second = self.fixture_git("commit", "-qm", f"feat: [{other}] 加入过长文件", ok=False)
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("行数", second.stdout + second.stderr)

class TestUpgrade(V8Base):
    def test_upgrade_keeps_custom_and_restores_missing(self):
        custom = self.project / "规则/03-检查与提交.md"
        custom.write_text(custom.read_text("utf-8") + "\n- 项目自己的补充\n", "utf-8")
        missing = self.project / "规则/05-复审与多AI.md"
        missing.unlink()
        result = run([INSTALL, "upgrade", self.project], cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("项目改过，保留不动", result.stdout)
        self.assertIn("补上新增或丢失", result.stdout)
        self.assertIn("项目自己的补充", custom.read_text("utf-8"))
        self.assertTrue(missing.is_file())

    def test_upgrade_updates_untouched_file_from_newer_base(self):
        alt = Path(self.tmp.name) / "alt"
        shutil.copytree(ROOT / "V8.1-母版", alt / "V8.1-母版")
        shutil.copytree(ROOT / "V8.1-工具", alt / "V8.1-工具")
        newer = alt / "V8.1-母版/规则/04-测试上线与回滚.md"
        newer.write_text(newer.read_text("utf-8") + "\n- 新版新增一条。\n", "utf-8")
        result = run([alt / "V8.1-工具/install.py", "upgrade", self.project], cwd=alt)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("升级", result.stdout)
        self.assertIn("新版新增一条", (self.project / "规则/04-测试上线与回滚.md").read_text("utf-8"))
        status = run([alt / "V8.1-工具/install.py", "status", self.project], cwd=alt)
        self.assertEqual(status.returncode, 0, status.stderr)


class TestHolesClosed(V8Base):
    def test_archive_rechecks_evidence(self):
        key = self.new_card()
        path = self.card_path(key)
        path.write_text(path.read_text("utf-8").replace("- 状态：开发中", "- 状态：待验收"), "utf-8")
        result = self.ledger("archive", key)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(any(x in result.stdout for x in ("未勾选", "Git 快照", "没有 V8 验证记录")), result.stdout)
        self.assertTrue(path.exists())

    def test_root_env_and_secret_scanned_when_staged(self):
        if not shutil.which("git", path=ENV.get("PATH")):
            self.skipTest("本机没有 git")
        self.write(".env", "SECRET=abc\n")
        self.write("3-测试数据区/note.txt", 'password = "supersecret123"\n')
        raw_run(["git", "init", "-q"], cwd=self.project)
        raw_run(["git", "add", "-f", ".env", "3-测试数据区/note.txt"], cwd=self.project)
        result = self.check("--staged")
        self.assertEqual(result.returncode, 1)
        self.assertGreaterEqual(result.stdout.count("凭据"), 2)
        self.assertIn(".env", result.stdout)
        self.assertIn("3-测试数据区/note.txt", result.stdout)

    def test_merge_commit_message_skipped(self):
        self.assertEqual(raw_run(["git", "init", "-q"], cwd=self.project).returncode, 0)
        (self.project / ".git/MERGE_HEAD").write_text("0" * 40 + "\n", "utf-8")
        message = self.write("merge_msg.txt", "Merge branch 'feat-x'\n")
        result = self.check("--message", message)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("跳过", result.stdout)

    def test_handoff_third_does_not_overwrite(self):
        for text in ("第一次", "第二次", "第三次"):
            self.assertEqual(self.ledger("handoff", "同分钟", text).returncode, 0)
        folder = self.project / "1-中文记忆库/会话交接"
        files = sorted(folder.glob("交接-*.md"))
        self.assertEqual(len(files), 3)
        joined = "".join(p.read_text("utf-8") for p in files)
        for word in ("第一次", "第二次", "第三次"):
            self.assertIn(word, joined)

    def test_extra_section_kept_after_progress(self):
        key = self.new_card()
        path = self.card_path(key)
        path.write_text(path.read_text("utf-8") + "\n## 手动备注\n这条要保留\n", "utf-8")
        self.assertEqual(self.ledger("progress", key, "记一笔").returncode, 0)
        self.assertIn("这条要保留", path.read_text("utf-8"))

    def test_uppercase_dir_name_flagged(self):
        self.write("2-代码区/demo/Views/BadDir/home.js", "export const a = 1;\n")
        self.write("2-代码区/demo/helper_copy.py", "x = 1\n")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("目录名用英文小写", result.stdout)
        self.assertIn("helper_copy.py", result.stdout)

    def test_warnings_shown_even_when_failing(self):
        self.write("2-代码区/demo-project/long_file.py", "x = 1\n" * 501)
        self.write("2-代码区/demo-project/docs/说明.md", "见 `missing_file.py`\n")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("行数", result.stdout)
        self.assertIn("文档体检", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=1)
