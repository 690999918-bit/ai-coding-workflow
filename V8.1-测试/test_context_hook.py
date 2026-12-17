"""双端上下文自动交接钩子的会话隔离、三态机、中途提醒、子目录定位与异常提示。"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from testlib import INSTALL, ROOT, python312_dir, run

HANDOFF_DIR_REL = Path("1-中文记忆库/会话交接")


def expected_handoff_rel(client, session_id):
    digest = hashlib.sha256(f"{client}:{session_id}".encode()).hexdigest()[:12]
    label = "Codex" if client == "codex" else "反重力"
    number = int(digest, 16) % 10000
    name = f"交接-测试 项目 副本-{label}-{number:04d}.md"
    return HANDOFF_DIR_REL / name


class HookFixture:
    def setUp(self):
        self.python_dir = python312_dir()
        if self.python_dir is None:
            self.skipTest("本机没有钩子能调用的 python3.12 命令")
        tmp = TemporaryDirectory(prefix="中文 空格 根目录 ")
        self.addCleanup(tmp.cleanup)
        self.outer = Path(tmp.name)
        self.root = self.outer / "测试 项目 副本"
        result = run([INSTALL, "init", self.root, "--name", "测试项目", "--slug", "test-proj",
                      "--template", "none"], cwd=ROOT)
        self.assert_hook_ok(result)
        self.memory = self.root / "1-中文记忆库"
        self.active = self.memory
        self.logs = self.outer / "会话 日志"
        self.logs.mkdir()

    def assert_hook_ok(self, result):
        if result.returncode != 0:
            raise AssertionError(result.stdout + result.stderr)

    def codex_command(self, event):
        cfg = json.loads((self.root / ".codex/hooks.json").read_text("utf8"))
        return cfg["hooks"][event][0]["hooks"][0]["command"]

    def agy_command(self, event):
        cfg = json.loads((self.root / ".agents/hooks.json").read_text("utf8"))
        return cfg["v8-context"][event][0]["command"]

    def run_shell_hook(self, cmd, payload, cwd, extra_env=None):
        env = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        env["PATH"] = str(self.python_dir) + os.pathsep + env.get("PATH", "")
        if extra_env:
            env.update(extra_env)
        result = subprocess.run(
            cmd, shell=True,
            input=json.dumps(payload, ensure_ascii=False).encode("utf8"),
            cwd=cwd, capture_output=True, timeout=15, env=env, check=False,
        )
        err = result.stderr.decode("utf8", "replace")
        self.assertEqual(result.returncode, 0, err)
        return json.loads(result.stdout.decode("utf8")), err

    def run_codex(self, event, payload, cwd=None, extra_env=None):
        body = dict(payload, hook_event_name=event)
        cmd = self.codex_command(event)
        out, _ = self.run_shell_hook(cmd, body, cwd or self.root, extra_env)
        return out

    def run_agy(self, event, payload, cwd=None, extra_env=None):
        body = dict(payload, hookEventName=event)
        target_cwd = cwd or (self.root / ".agents")
        out, _ = self.run_shell_hook(self.agy_command(event), body, target_cwd, extra_env)
        return out

    def run_ledger(self, *args):
        ledger = self.root / ".agents/scripts/ledger.py"
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(ledger), *args],
            cwd=self.root, capture_output=True, timeout=10, check=False,
        )
        output = (result.stdout + result.stderr).decode("utf8", "replace")
        self.assertEqual(result.returncode, 0, output)
        return output

    def write_codex_log(self, name, readings, extra_rows=None):
        path = self.logs / name
        rows = []
        for used in readings:
            info = (None if used is None else {
                "last_token_usage": {"total_tokens": used}, "model_context_window": 258400})
            rows.append({"type": "event_msg", "payload": {"type": "token_count", "info": info}})
        rows.extend(extra_rows or [])
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", "utf8")
        return str(path)

    def write_agy_log(self, name, model, inp, cached, out, extra_rows=None):
        path = self.logs / name
        rows = [{"type": "PLANNER_RESPONSE", "model": model, "input_tokens": inp,
                 "cache_read_tokens": cached, "output_tokens": out}]
        rows.extend(extra_rows or [])
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", "utf8")
        return str(path)


class ContextHookTest(HookFixture, unittest.TestCase):
    def test_1_concurrent_isolation_startup_selection_and_gitignore(self):
        log_a = self.write_codex_log("ca.jsonl", [215000])
        log_b = self.write_codex_log("cb.jsonl", [220000])

        def trigger(pair):
            sid, log = pair
            payload = {"session_id": sid, "turn_id": "t1", "transcript_path": log}
            return self.run_codex("Stop", payload)

        with ThreadPoolExecutor(max_workers=2) as pool:
            out_a, out_b = list(pool.map(trigger, [("sess-alpha", log_a), ("sess-beta", log_b)]))

        rel_a = expected_handoff_rel("codex", "sess-alpha")
        rel_b = expected_handoff_rel("codex", "sess-beta")
        self.assertNotEqual(rel_a, rel_b)
        self.assertEqual(out_a["decision"], "block")
        self.assertEqual(out_b["decision"], "block")
        self.assertIn(rel_a.as_posix(), out_a["reason"])
        self.assertIn(rel_b.as_posix(), out_b["reason"])

        file_a = self.root / rel_a
        file_a.parent.mkdir(parents=True, exist_ok=True)
        file_a.write_text("# 订单模块金额排查\n- 已定位税率字段\n", "utf8")
        single = self.run_codex("SessionStart", {"session_id": "sess-new-1", "source": "startup"})
        ctx1 = single["hookSpecificOutput"]["additionalContext"]
        self.assertIn("订单模块金额排查", ctx1)
        self.assertNotIn("已定位税率字段", ctx1)
        self.assertIn(rel_a.as_posix(), ctx1)

        file_b = self.root / rel_b
        file_b.write_text("# 财务回传只读复审\n- 秘密正文不应在多份时自动混入\n", "utf8")
        multi = self.run_codex("SessionStart", {"session_id": "sess-new-2", "source": "startup"})
        ctx2 = multi["hookSpecificOutput"]["additionalContext"]
        self.assertIn("订单模块金额排查", ctx2)
        self.assertIn("财务回传只读复审", ctx2)
        self.assertNotIn("秘密正文不应在多份时自动混入", ctx2)
        own = self.run_codex("SessionStart", {"session_id": "sess-beta", "source": "resume"})
        ctx_own = own["hookSpecificOutput"]["additionalContext"]
        self.assertIn("秘密正文不应在多份时自动混入", ctx_own)

        git_exe = shutil.which("git", path=os.environ.get("PATH")) or str(
            Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/native/git/cmd/git.exe"
        )
        if Path(git_exe).is_file():
            subprocess.run([git_exe, "init", "-b", "main"], cwd=self.root, capture_output=True, check=True)
            ign = subprocess.run([git_exe, "check-ignore", rel_a.as_posix()], cwd=self.root,
                                 capture_output=True, check=False)
            self.assertEqual(ign.returncode, 0, "会话交接目录必须被 .gitignore 忽略")

    def test_topic_and_legacy_resume(self):
        log = self.write_codex_log("topic.jsonl", [220000])
        sid = "topic"
        args = {"session_id": sid, "turn_id": "1", "transcript_path": log}
        prompt = self.run_codex("Stop", args)["reason"]
        rel = expected_handoff_rel("codex", sid)
        self.assertIn(rel.as_posix(), prompt)
        self.assertIn("中文主题", prompt)
        topic = self.root / rel.with_name(rel.name.replace(self.root.name, "盯盘模块"))
        topic.write_text("# 盯盘模块\n本会话进度", "utf8")
        self.assertEqual(self.run_codex("Stop", dict(args, turn_id="2")), {})
        legacy_id = hashlib.sha256(b"codex:old").hexdigest()[:12]
        old = topic.parent / f"交接-codex-{legacy_id}.md"
        old.write_text("# 旧版交接\n旧版进度", "utf8")
        for key, own, other in [(sid, "本会话进度", "旧版进度"), ("old", "旧版进度", "本会话进度")]:
            start = self.run_codex("SessionStart", {"session_id": key, "source": "resume"})
            text = start["hookSpecificOutput"]["additionalContext"]
            self.assertIn(own, text)
            self.assertNotIn(other, text)
        self.run_codex("PreCompact", args)
        again = self.run_codex("Stop", dict(args, turn_id="3",
                                            transcript_path=self.write_codex_log("new", [230000])))
        self.assertIn(topic.name, again["reason"])
        self.assertTrue(old.exists())

    def test_short_id_collision(self):
        log = self.write_codex_log("collision.jsonl", [220000])

        def trigger(sid):
            payload = {"session_id": sid, "turn_id": "t", "transcript_path": log}
            return self.run_codex("Stop", payload)["reason"]

        ids = ["session14", "session15"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            prompts = list(pool.map(trigger, ids))
        for i, prompt in enumerate(prompts):
            self.assertRegex(prompt, r"交接-测试 项目 副本-Codex-394[78]\.md")
            name = re.search(r"交接-测试 项目 副本-Codex-\d{4}\.md", prompt)[0]
            self.assertNotIn(name, prompts[1 - i])
            (self.root / HANDOFF_DIR_REL / name).write_text(f"# 模块\n正文{i}", "utf8")
        for i, sid in enumerate(ids):
            start = self.run_codex("SessionStart", {"session_id": sid})
            text = start["hookSpecificOutput"]["additionalContext"]
            self.assertIn(f"正文{i}", text)
            self.assertNotIn(f"正文{1 - i}", text)

    def test_antigravity_topic_and_unclaimed_file(self):
        sid = "agy-topic"
        rel = expected_handoff_rel("antigravity", sid)
        stale = self.root / rel
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text("# 历史文件\n原文保留", "utf8")
        log = self.write_agy_log("topic.jsonl", "gemini", 820000, 0, 0)
        args = {"conversationId": sid, "transcriptPath": log}
        prompt = self.run_agy("Stop", args)["reason"]
        self.assertNotIn(rel.name, prompt)
        suffix = re.search(r"反重力-\d{4}\.md", prompt)[0]
        path = stale.with_name(f"交接-投放策略-{suffix}")
        path.write_text("# 投放策略\n本次进度", "utf8")
        self.assertEqual(self.run_agy("Stop", args), {})
        result = self.run_agy("SessionStart", {"conversationId": sid})
        text = result["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("本次进度", text)
        self.assertNotIn("原文保留", text)
        self.assertEqual(stale.read_text("utf8"), "# 历史文件\n原文保留")

    def test_2_readonly_reviewer_not_assigned_progress(self):
        self.run_ledger("new", "订单重构")
        log = self.write_codex_log("rev.jsonl", [220000])
        payload = {"session_id": "reviewer-99", "turn_id": "r1", "transcript_path": log}
        out = self.run_codex("Stop", payload)
        self.assertEqual(out["decision"], "block")
        self.assertNotIn("progress", out["reason"])

    def test_5_subdir_2_code_area_and_foreign_git_isolation(self):
        sub = self.root / "2-代码区/订单 子服务"
        sub.mkdir(parents=True, exist_ok=True)
        log = self.write_codex_log("sub.jsonl", [215000])
        out = self.run_codex("Stop", {"session_id": "sub-s1", "turn_id": "s1",
                                      "transcript_path": log}, cwd=sub)
        self.assertEqual(out["decision"], "block")
        foreign = self.root / "2-代码区/第三方独立仓"
        (foreign / ".git").mkdir(parents=True)
        isolated = self.run_codex("Stop", {"session_id": "sub-s2", "turn_id": "s2",
                                           "transcript_path": log}, cwd=foreign)
        self.assertEqual(isolated, {})

    def test_6_long_truncation_notice(self):
        rel = expected_handoff_rel("antigravity", "long-sess")
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# 超长交接记录\n" + ("关键排查细节-" * 600) + "\n", "utf8")
        agy_start = self.run_agy("SessionStart", {"conversationId": "reader-sess"})
        msg = agy_start["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("已截断", msg)
        self.assertIn(rel.as_posix(), msg)


if __name__ == "__main__":
    unittest.main()
