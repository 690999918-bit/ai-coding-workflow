"""大对话压缩与交接提醒。"""

import json
import unittest
from pathlib import Path

from test_context_hook import HookFixture, expected_handoff_rel


class UsageTest(HookFixture, unittest.TestCase):
    def test_3_three_states_retry_written_and_compaction_cycles(self):
        sid = "cycle-sess"
        rel = expected_handoff_rel("codex", sid)
        handoff = self.root / rel

        log1 = self.write_codex_log("c1.jsonl", [210000, None])
        first = self.run_codex(
            "Stop", {"session_id": sid, "turn_id": "t1", "transcript_path": log1}
        )
        self.assertEqual(first["decision"], "block")

        same_turn = self.run_codex(
            "Stop",
            {"session_id": sid, "turn_id": "t1", "stop_hook_active": True, "transcript_path": log1},
        )
        self.assertEqual(same_turn, {})

        handoff.parent.mkdir(parents=True, exist_ok=True)
        handoff.write_text("   \n", "utf8")
        retry = self.run_codex(
            "Stop", {"session_id": sid, "turn_id": "t2", "transcript_path": log1}
        )
        self.assertEqual(retry["decision"], "block")

        handoff.write_text("# 第一轮交接\n- 已完成 239K 前现场保存\n", "utf8")
        log_239 = self.write_codex_log("c239.jsonl", [239000])
        no_repeat = self.run_codex(
            "Stop", {"session_id": sid, "turn_id": "t3", "transcript_path": log_239}
        )
        self.assertEqual(no_repeat, {})

        log_30 = self.write_codex_log("c30.jsonl", [239000, 30000])
        self.assertEqual(
            self.run_codex("Stop", {"session_id": sid, "turn_id": "t4", "transcript_path": log_30}),
            {},
        )
        log_207 = self.write_codex_log("c207.jsonl", [239000, 30000, 207000])
        retrigger = self.run_codex(
            "Stop", {"session_id": sid, "turn_id": "t5", "transcript_path": log_207}
        )
        self.assertEqual(retrigger["decision"], "block")

        handoff.write_text("# 第二轮交接\n- 207K 重新跨线已更新\n", "utf8")
        self.assertEqual(
            self.run_codex(
                "Stop", {"session_id": sid, "turn_id": "t6", "transcript_path": log_207}
            ),
            {},
        )

        self.assertEqual(
            self.run_codex(
                "PreCompact", {"session_id": sid, "turn_id": "t7", "transcript_path": log_207}
            ),
            {},
        )
        stale_post = self.run_codex(
            "PostToolUse", {"session_id": sid, "turn_id": "t8", "transcript_path": log_207}
        )
        self.assertEqual(stale_post, {})

        log_direct_cross = self.write_codex_log("c_direct.jsonl", [239000, 30000, 207000, 207000])
        direct = self.run_codex(
            "Stop", {"session_id": sid, "turn_id": "t8", "transcript_path": log_direct_cross}
        )
        self.assertEqual(direct["decision"], "block")

        handoff.write_text("# 第三轮交接\n- 239K 保存后无 PreCompact 直接降到 207K\n", "utf8")
        log_high_again = self.write_codex_log("c_239_b.jsonl", [239000])
        self.assertEqual(
            self.run_codex(
                "Stop", {"session_id": sid, "turn_id": "t9", "transcript_path": log_high_again}
            ),
            {},
        )
        log_drop_cross = self.write_codex_log("c_207_b.jsonl", [207000])
        drop_cross = self.run_codex(
            "Stop", {"session_id": sid, "turn_id": "t10", "transcript_path": log_drop_cross}
        )
        self.assertEqual(drop_cross["decision"], "block")

    def test_4_midturn_lag_and_precompact_unhanded_protection(self):
        sid = "mid-codex"
        rel = expected_handoff_rel("codex", sid)
        tool_row = {
            "type": "response_item",
            "payload": {"type": "custom_tool_call_output", "output": "A" * 48000},
        }
        lag_log = self.write_codex_log("lag.jsonl", [198000], extra_rows=[tool_row])
        mid = self.run_codex(
            "PostToolUse", {"session_id": sid, "turn_id": "m1", "transcript_path": lag_log}
        )
        self.assertNotIn("decision", mid)
        self.assertEqual(mid["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn(rel.as_posix(), mid["hookSpecificOutput"]["additionalContext"])

        self.assertEqual(
            self.run_codex(
                "PostToolUse", {"session_id": sid, "turn_id": "m1", "transcript_path": lag_log}
            ),
            {},
        )

        pre = self.run_codex(
            "PreCompact",
            {"session_id": sid, "turn_id": "m1", "trigger": "auto", "transcript_path": lag_log},
        )
        self.assertEqual(pre, {})
        self.assertFalse((self.root / rel).exists(), "PreCompact 严禁转存原始对话文本")

        after_compact = self.run_codex("SessionStart", {"session_id": sid, "source": "compact"})
        notice = after_compact["hookSpecificOutput"]["additionalContext"]
        self.assertIn("压缩", notice)
        self.assertIn(rel.as_posix(), notice)
        self.assertIn("中文主题", notice)

        agy_sid = "mid-agy"
        agy_rel = expected_handoff_rel("antigravity", agy_sid)
        agy_log = self.write_agy_log("agy_mid.jsonl", "claude-opus-5-5-high", 4000, 158000, 2000)
        pre_inv = self.run_agy(
            "PreInvocation",
            {"conversationId": agy_sid, "invocationNum": 1, "transcriptPath": agy_log},
        )
        msg = pre_inv["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn(agy_rel.as_posix(), msg)
        self.assertEqual(
            self.run_agy(
                "PreInvocation",
                {"conversationId": agy_sid, "invocationNum": 2, "transcriptPath": agy_log},
            ),
            {},
        )
        (self.root / agy_rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / agy_rel).write_text("# 反重力中途已保存\n- 已核实\n", "utf8")
        stop_payload = {
            "conversationId": agy_sid,
            "terminationReason": "NO_TOOL_CALL",
            "transcriptPath": agy_log,
        }
        self.assertEqual(self.run_agy("Stop", stop_payload), {})

    def test_7_unhanded_compact_retries_at_low_tokens_until_saved(self):
        sid = "compact-retry"
        rel = expected_handoff_rel("codex", sid)
        handoff = self.root / rel

        hi_log = self.write_codex_log("cr_hi.jsonl", [220000])
        r1 = self.run_codex(
            "PostToolUse", {"session_id": sid, "turn_id": "t1", "transcript_path": hi_log}
        )
        self.assertIn("hookSpecificOutput", r1)

        self.assertEqual(
            self.run_codex(
                "PreCompact",
                {"session_id": sid, "turn_id": "t1", "trigger": "auto", "transcript_path": hi_log},
            ),
            {},
        )
        start_notice = self.run_codex("SessionStart", {"session_id": sid, "source": "compact"})
        self.assertIn("压缩", start_notice["hookSpecificOutput"]["additionalContext"])

        low_30 = self.write_codex_log("cr_30.jsonl", [30000])
        m2_first = self.run_codex(
            "PostToolUse", {"session_id": sid, "turn_id": "t2", "transcript_path": low_30}
        )
        self.assertIn("压缩", m2_first["hookSpecificOutput"]["additionalContext"])
        m2_second = self.run_codex(
            "PostToolUse", {"session_id": sid, "turn_id": "t2", "transcript_path": low_30}
        )
        self.assertEqual(m2_second, {}, "同一低读数轮次内 PostToolUse 至多提醒一次")

        low_32 = self.write_codex_log("cr_32.jsonl", [30000, 32000])
        stop_t3 = self.run_codex(
            "Stop", {"session_id": sid, "turn_id": "t3", "transcript_path": low_32}
        )
        self.assertEqual(stop_t3.get("decision"), "block", "压缩后未写交接在后续轮 Stop 必须重试")
        self.assertEqual(
            self.run_codex(
                "Stop",
                {
                    "session_id": sid,
                    "turn_id": "t3",
                    "stop_hook_active": True,
                    "transcript_path": low_32,
                },
            ),
            {},
        )

        handoff.parent.mkdir(parents=True, exist_ok=True)
        handoff.write_text("# 压缩后补齐交接\n- 已核对代码差异\n", "utf8")
        low_33 = self.write_codex_log("cr_33.jsonl", [30000, 32000, 33000])
        self.assertEqual(
            self.run_codex(
                "PostToolUse", {"session_id": sid, "turn_id": "t4", "transcript_path": low_33}
            ),
            {},
        )
        self.assertEqual(
            self.run_codex(
                "Stop", {"session_id": sid, "turn_id": "t4", "transcript_path": low_33}
            ),
            {},
        )

    def test_8_minor_fluctuation_and_lag_rollback_do_not_retrigger(self):
        sid = "jitter-sess"
        handoff = self.root / expected_handoff_rel("codex", sid)
        log_path = Path(self.write_codex_log("jitter.jsonl", [240000]))

        first = self.run_codex(
            "PostToolUse", {"session_id": sid, "turn_id": "j1", "transcript_path": str(log_path)}
        )
        self.assertIn("hookSpecificOutput", first)
        handoff.parent.mkdir(parents=True, exist_ok=True)
        handoff.write_text("# 240K 交接已保存\n- 正常记录\n", "utf8")

        def append_tokens(val, extra=None):
            row = {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {"total_tokens": val},
                        "model_context_window": 258400,
                    },
                },
            }
            with log_path.open("a", encoding="utf8") as handle:
                handle.write(json.dumps(row) + "\n")
                if extra:
                    handle.write(json.dumps(extra) + "\n")

        append_tokens(240050)
        self.assertEqual(
            self.run_codex(
                "PostToolUse",
                {"session_id": sid, "turn_id": "j1", "transcript_path": str(log_path)},
            ),
            {},
        )
        append_tokens(240049)
        self.assertEqual(
            self.run_codex(
                "PostToolUse",
                {"session_id": sid, "turn_id": "j1", "transcript_path": str(log_path)},
            ),
            {},
            "同轮及微小回落 240050->240049 不得再次提醒",
        )
        self.assertEqual(
            self.run_codex(
                "PostToolUse",
                {"session_id": sid, "turn_id": "j2", "transcript_path": str(log_path)},
            ),
            {},
        )
        self.assertEqual(
            self.run_codex(
                "Stop",
                {"session_id": sid, "turn_id": "j2", "transcript_path": str(log_path)},
            ),
            {},
        )
        with log_path.open("a", encoding="utf8") as handle:
            compact_row = {"type": "event_msg", "payload": {"type": "context_compacted"}}
            handle.write(json.dumps(compact_row) + "\n")
        append_tokens(239500)
        explicit_compact = self.run_codex(
            "PostToolUse",
            {"session_id": sid, "turn_id": "j3", "transcript_path": str(log_path)},
        )
        self.assertIn("hookSpecificOutput", explicit_compact, "日志出现明确压缩事件后微降跨线应重置触发")

        sid2 = "lag-rollback"
        handoff2 = self.root / expected_handoff_rel("codex", sid2)
        tool_row = {
            "type": "response_item",
            "payload": {"type": "custom_tool_call_output", "output": "B" * 48000},
        }
        lag_path = Path(self.write_codex_log("lag_rb.jsonl", [198000], extra_rows=[tool_row]))
        self.assertIn(
            "hookSpecificOutput",
            self.run_codex(
                "PostToolUse",
                {"session_id": sid2, "turn_id": "k1", "transcript_path": str(lag_path)},
            ),
        )
        handoff2.parent.mkdir(parents=True, exist_ok=True)
        handoff2.write_text("# 估算跨线后已保存\n- 内容\n", "utf8")
        with lag_path.open("a", encoding="utf8") as handle:
            row = {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {"total_tokens": 208000},
                        "model_context_window": 258400,
                    },
                },
            }
            handle.write(json.dumps(row) + "\n")
        self.assertEqual(
            self.run_codex(
                "PostToolUse",
                {"session_id": sid2, "turn_id": "k2", "transcript_path": str(lag_path)},
            ),
            {},
            "滞后估算 210K 回落到真实读数 208K 不得误判为压缩",
        )
