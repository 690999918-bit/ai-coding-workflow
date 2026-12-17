"""跨分支、提交快照、历史上限、简报与随包试跑的回归验证。"""

import json
import sys

from testlib import ROOT, V8Base, raw_run, run


class RegressionTest(V8Base):
    source = "2-代码区/demo-project/src/total.py"

    def git(self, *args, ok=True):
        result = raw_run(["git", *args], cwd=self.project)
        if ok:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def init_repo(self):
        cfg = json.loads((self.project / ".agents/project.json").read_text("utf8"))
        key = self.new_card(title="初始化")
        self.fixture_baseline(with_test=not bool(cfg.get("check_cmd")))
        return key

    def test_two_branches_merge_and_progress(self):
        self.init_repo()
        self.git("switch", "-c", "orders")
        order = self.new_card(title="订单查询")
        self.git("add", ".")
        self.git("commit", "-qm", f"feat: [{order}] 订单查询")
        self.git("switch", "main")
        client = self.new_card(title="客户筛选")
        self.git("add", ".")
        self.git("commit", "-qm", f"feat: [{client}] 客户筛选")
        self.git("merge", "orders", "--no-edit")
        result = self.ledger("progress", order, "仅属于订单的记录")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotEqual(order, client)
        self.assertIn("仅属于订单", self.ledger("resume", order).stdout)
        self.assertNotIn("仅属于订单", self.ledger("resume", client).stdout)
        self.assertEqual(self.check().returncode, 0)

    def test_review_before_commit_even_without_protected_paths(self):
        other = self.init_repo()
        key = self.new_card(title="跨模块改动")
        self.assertEqual(self.ledger("risk", key, "高").returncode, 0)
        self.write(self.source, "x = 1\n")
        self.git("add", self.source)
        message = f"feat: [{key}] 跨模块改动"
        self.assertNotEqual(self.git("commit", "-qm", message, ok=False).returncode, 0)
        self.git("add", self.card_path(key))
        refused = self.git("commit", "-qm", message, ok=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("复审", refused.stdout + refused.stderr)
        self.assertEqual(self.ledger("finish", key, "模拟导出一行符合预期").returncode, 0)
        self.fixture_review(key)
        self.assertEqual(self.ledger("set", key, "待验收").returncode, 0)
        self.assertNotEqual(self.git("commit", "-qm", message, ok=False).returncode, 0)
        self.git("add", self.card_path(key))
        wrong = self.git("commit", "-qm", f"fix: [{other}] 错误编号", ok=False)
        self.assertNotEqual(wrong.returncode, 0)
        self.assertIn("编号不一致", wrong.stdout + wrong.stderr)
        self.git("commit", "-qm", message)
        self.write(self.source, "x = 2\n")
        self.git("add", self.source)
        self.assertNotEqual(self.git("commit", "-qm", message, ok=False).returncode, 0)

    def test_commit_needs_index_card_and_allows_archive(self):
        self.init_repo()
        key = self.new_card(title="普通导出")
        self.write(self.source, "x = 1\n")
        self.git("add", self.source)
        message = f"feat: [{key}] 普通导出"
        refused = self.git("commit", "-qm", message, ok=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("暂存", refused.stdout + refused.stderr)
        self.assertEqual(self.ledger("finish", key, "模拟导出两行正常").returncode, 0)
        self.git("add", self.card_path(key))
        self.git("commit", "-qm", message)
        self.fixture_archive(key)
        self.git("add", "1-中文记忆库")
        self.git("commit", "-qm", f"docs: [{key}] 归档导出任务")

    def test_medium_card_is_checked_before_cache_and_merge(self):
        other = self.init_repo()
        key = self.new_card(title="跨模块导出")
        self.assertEqual(self.ledger("risk", key, "中").returncode, 0)
        self.write(self.source, "x = 1\n")
        self.git("add", self.source, self.card_path(key))
        self.assertEqual(self.check().returncode, 0)
        staged = self.check("--staged")
        self.assertNotEqual(staged.returncode, 0)
        self.assertIn("复审", staged.stdout)
        result = self.git("commit", "-qm", f"fix: [{other}] 另一张单", ok=False)
        self.assertNotEqual(result.returncode, 0)
        merge = self.write(".git/MERGE_HEAD", self.git("rev-parse", "HEAD").stdout)
        self.assertNotEqual(self.check("--message", merge).returncode, 0)

    def test_duplicate_refused_including_archive_and_merge(self):
        key = self.init_repo()
        path = self.card_path(key)
        before = path.read_bytes()
        self.write(f"1-中文记忆库/历史归档/任务单-{key}.md", path.read_text("utf8"))
        self.git("add", ".")
        marker = self.write(".git/MERGE_HEAD", "0" * 40)
        for res in (self.ledger("progress", key, "不能写"), self.ledger("resume", key),
                    self.check(), self.check("--staged"), self.check("--message", marker)):
            self.assertNotEqual(res.returncode, 0, res.stdout)
            self.assertIn("编号重复", res.stdout)
            self.assertNotIn("Traceback", res.stderr)
        self.assertEqual(before, path.read_bytes())

    def prepare_sum(self):
        self.write(self.source, "def total(a, b):\n    return a + b\n")
        self.write("2-代码区/demo-project/src/verify.py", "from total import total\nassert total(2, 3) == 5\n")
        cfg = self.project / ".agents/project.json"
        data = json.loads(cfg.read_text("utf8"))
        data["check_cmd"] = f'"{sys.executable}" -B 2-代码区/demo-project/src/verify.py'
        cfg.write_text(json.dumps(data), "utf8")
        return self.init_repo()

    def test_real_commit_uses_index_even_with_cache(self):
        self.prepare_sum()
        key = self.new_card(title="合计修复")
        self.write(self.source, "def total(a, b):\n    return a - b\n")
        self.git("add", self.source)
        good = "def total(a, b):\n    return sum((a, b))\n"
        self.write(self.source, good)
        self.assertEqual(self.check().returncode, 0)
        self.assertNotEqual(self.check("--staged", "--quick").returncode, 0)
        self.assertNotEqual(self.ledger("finish", key, "合计测试核对 2+3").returncode, 0)
        self.git("add", self.source)
        self.fixture_finish(key, "运行合计测试核对 2+3")
        self.fixture_stage_card(key)
        self.write(self.source, "raise RuntimeError('未暂存的同事草稿')\n")
        self.assertNotEqual(self.git("commit", "-qm", f"fix: [{key}] 合计修复", ok=False).returncode, 0)
        self.write(self.source, good)
        self.git("commit", "-qm", f"fix: [{key}] 合计修复")
        self.assertEqual(self.git("show", "HEAD:" + self.source).stdout, good)

    def test_untracked_dependency_cannot_hide_broken_commit(self):
        self.prepare_sum()
        key = self.new_card(title="新依赖")
        self.write("2-代码区/demo-project/src/rate.py", "rate = 1\n")
        self.write(self.source, "from rate import rate\ndef total(a, b):\n    return (a + b) * rate\n")
        self.git("add", self.source)
        self.assertEqual(self.check().returncode, 0)
        self.assertNotEqual(self.check("--staged").returncode, 0)
        self.assertNotEqual(self.ledger("finish", key, "核对合计测试").returncode, 0)
        self.git("add", "2-代码区/demo-project/src/rate.py")
        self.fixture_finish(key, "运行合计测试并核对真实返回值")
        self.fixture_stage_card(key)
        self.assertEqual(self.check("--staged").returncode, 0)

    def test_merge_with_git_pointer_checks_combined_result(self):
        self.prepare_sum()
        self.git("init", "--separate-git-dir", str(self.project.parent / "metadata"))
        self.assertTrue((self.project / ".git").is_file())
        # 仅在测试夹具中构造两条各自通过的历史，正式合并仍使用实际门禁。
        self.git("switch", "-c", "formula")
        self.write(self.source, "def total(a, b):\n    return a + 3\n")
        self.git("add", self.source)
        self.git("-c", "core.hooksPath=" + str(self.project.parent / "no-hooks"), "commit", "-qm", "fixture formula")
        self.git("switch", "main")
        self.write("2-代码区/demo-project/src/verify.py", "from total import total\nassert total(3, 2) == 5\n")
        self.git("add", ".")
        self.git("-c", "core.hooksPath=" + str(self.project.parent / "no-hooks"), "commit", "-qm", "fixture swapped test")
        key = self.new_card(title="合并公式")
        merged = self.git("merge", "formula", "--no-edit", "-m", f"fix: [{key}] 合并公式", ok=False)
        self.assertNotEqual(merged.returncode, 0)
        self.assertIn("项目快查未通过", self.check().stdout)
        self.write(self.source, "def total(a, b):\n    return sum((a, b))\n")
        self.git("add", self.source)
        self.fixture_finish(key, "修复合并后实际测试 3+2")
        self.fixture_stage_card(key)
        self.git("commit", "--no-edit")
        self.assertEqual(len(self.git("rev-list", "--parents", "-n", "1", "HEAD").stdout.split()), 3)

    def test_baseline_shrinks_and_never_reopens(self):
        self.write(self.source, "x = 1\n" * 520)
        self.assertEqual(self.check("--baseline").returncode, 0)
        self.write(self.source, "x = 1\n" * 510)
        self.assertEqual(self.check("--baseline").returncode, 0)
        self.write(self.source, "x = 1\n" * 700)
        self.assertNotEqual(self.check("--baseline").returncode, 0)
        self.assertNotEqual(self.check().returncode, 0)
        self.write(self.source, "x = 1\n" * 515)
        self.assertNotEqual(self.check().returncode, 0)
        self.write(self.source, "x = 1\n" * 500)
        self.assertEqual(self.check("--baseline").returncode, 0)
        self.assertEqual(self.check().returncode, 0)
        self.write(self.source, "x = 1\n" * 501)
        self.assertNotEqual(self.check("--baseline").returncode, 0)
        self.assertNotEqual(self.check().returncode, 0)

    def test_baseline_rejects_new_file_or_dimension(self):
        deep = "if a:\n    if b:\n        if c:\n            if d:\n                pass\n"
        self.write(self.source, deep)
        self.assertEqual(self.check("--baseline").returncode, 0)
        for path, data in [(self.source, deep + "x = 1\n" * 510),
                           (self.source, deep.replace("pass", "if e:\n                    pass")),
                           ("2-代码区/demo-project/src/other.py", deep)]:
            self.write(self.source, deep)
            self.write(path, data)
            self.assertNotEqual(self.check("--baseline").returncode, 0)
            self.assertNotEqual(self.check().returncode, 0)

    def test_long_rules_keep_three_cards_at_session_start(self):
        keys = [self.new_card(title="任务" + str(i) + "甲" * 450) for i in range(3)]
        for key in keys:
            self.ledger("progress", key, "已验证列表" + "乙" * 200, "--next", "复查导出" + "丙" * 400)
        for prefix in ("01", "02", "03"):
            path = next((self.project / "1-中文记忆库").glob(prefix + "-*.md"))
            path.write_text("- " + "规则正文" * 500 + "\n- 尾部约束\n", "utf8")
        start = run([".agents/scripts/context_hook.py"], cwd=self.project,
                    stdin=json.dumps({"hook_event_name": "SessionStart", "session_id": "long"}))
        brief = json.loads(start.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertLessEqual(len(brief), 1600)
        for key in keys:
            self.assertIn(key, brief)
        self.assertEqual(brief.count("复查导出"), 3)
        self.assertEqual(brief.count("已验证列表"), 3)
        self.assertIn("截断", brief)
        self.assertIn("pending", brief)
        self.assertEqual(self.ledger("pending").stdout.count("尾部约束"), 3)

    def test_card_no_blank_line_growth_and_conflict_rule(self):
        agents_text = (self.project / "AGENTS.md").read_text("utf8")
        self.assertIn("记忆库与现有代码冲突时先向负责人核实", agents_text)
        key = self.new_card(title="多次保存防空行膨胀", goals=("多次保存格式稳定",))
        path = self.card_path(key)
        bloated = path.read_text("utf8").replace("## 范围和限制", "\n\n\n\n## 范围和限制")
        path.write_text(bloated, encoding="utf8", newline="\n")
        for step in range(1, 5):
            res = self.ledger("progress", key, f"第 {step} 次推进并核对记录", "--next", f"执行第 {step + 1} 步")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        final_text = path.read_text("utf8")
        self.assertNotIn("\n\n\n", final_text)
        self.assertIn("第 4 次推进并核对记录", final_text)
        self.assertEqual(self.check().returncode, 0)
