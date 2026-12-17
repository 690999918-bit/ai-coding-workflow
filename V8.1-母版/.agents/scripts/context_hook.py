"""V8.1 三端（Codex / 反重力 / Claude Code）上下文 80% 自动交接与新会话接力钩子。"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from approval import confirm, deny
from common import start_hint
from context_usage import extract_usage, parse_json_obj
from guard import handle_pre_tool_use
from handoff import build_handoff_section

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MAP_REL = Path("1-中文记忆库/00-项目总览与代码地图.md")
HANDOFF_DIR_REL = Path("1-中文记忆库/会话交接")
CLIENT_LABELS = {"codex": "Codex", "antigravity": "反重力", "claude": "Claude"}
TAGGED_RE = re.compile(r".*-(?:Codex|反重力|Claude)-\d{4}\.md$")
MAX_PENDING_CHARS = 1500


def is_business_project(root):
    return root.name != "00-标准项目样板" and (root / MAP_REL).is_file()


def threshold_ratio():
    raw = (os.environ.get("V8_CONTEXT_THRESHOLD") or os.environ.get(f"V{7}_CONTEXT_THRESHOLD") or os.environ.get("V6_CONTEXT_THRESHOLD", "0.80")).strip()
    try:
        value = float(raw)
    except ValueError:
        return 0.80
    return value if 0.10 <= value <= 0.99 else 0.80


def _is_claude_payload(payload):
    if "permission_mode" in payload:
        return True
    tpath = str(payload.get("transcript_path") or "").replace("\\", "/").lower()
    if "/.claude/" in tpath:
        return True
    return bool(os.environ.get("CLAUDE_PROJECT_DIR") or os.environ.get("CLAUDECODE"))


def detect_client(payload):
    if "hookEventName" in payload or "conversationId" in payload:
        return "antigravity"
    if _is_claude_payload(payload):
        return "claude"
    return "codex"


def session_slug(client, payload):
    key = "conversationId" if client == "antigravity" else "session_id"
    raw_id = str(payload.get(key) or "").strip() or "anonymous"
    short = hashlib.sha256(f"{client}:{raw_id}".encode()).hexdigest()[:12]
    return f"{client}-{short}"


def reserve_tag(folder, slug):
    client, digest = slug.split("-")
    label = CLIENT_LABELS.get(client, "Codex")
    slots = folder / ".编号"
    slots.mkdir(parents=True, exist_ok=True)
    start = int(digest, 16) % 10000
    for offset in range(10000):
        tag = f"{label}-{(start + offset) % 10000:04d}"
        slot = slots / tag
        if not slot.exists() and any(folder.glob(f"交接-*-{tag}.md")):
            continue
        if claim_slot(slot, slug):
            return tag
    raise ValueError(f"{label} 的四位交接编号已用完")


def claim_slot(slot, slug):
    # 独占创建，避免两个窗口在交接正文写出之前拿到相同编号。
    try:
        with slot.open("x", encoding="utf8") as handle:
            handle.write(slug)
    except FileExistsError:
        return slot.read_text("utf8") == slug
    return True


def handoff_path_for(root, slug, state):
    folder = root / HANDOFF_DIR_REL
    tag = state.get("handoff_tag")
    if not tag:
        return folder / f"交接-{slug}.md"
    if not re.fullmatch(r"(Codex|反重力|Claude)-[0-9]{4}", tag):
        raise ValueError("会话交接编号异常")
    matches = list(folder.glob(f"交接-*-{tag}.md"))
    if len(matches) > 1:
        raise ValueError(f"交接编号 {tag} 对应多个文件，请核对后再写入")
    return matches[0] if matches else folder / f"交接-{root.name}-{tag}.md"


def state_rel(slug):
    return HANDOFF_DIR_REL / f".state-{slug}.json"


def file_fingerprint(path):
    if not path.is_file():
        return ""
    try:
        body = path.read_text("utf8", errors="replace").strip()
    except OSError as exc:
        sys.stderr.write(f"[context_hook] 读取交接单失败 ({path.name}): {exc}\n")
        return ""
    if not body:
        return ""
    return hashlib.sha256(body.encode("utf8")).hexdigest()


def default_state():
    return {"status": "ready", "baseline_fp": "", "manual_base_ns": 0, "stop_turn": "",
            "mid_turn": "", "agy_turn_seq": 0, "last_used": 0, "last_record_pos": -1,
            "compact_reset_sig": "", "unhanded_compact": False, "awaiting_agy_cont": False}


def load_state(path):
    base = default_state()
    if not path.is_file():
        return base
    try:
        loaded = json.loads(path.read_text("utf8"))
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"[context_hook] 状态文件读取异常，已重建 ({path.name}): {exc}\n")
        return base
    if not isinstance(loaded, dict):
        sys.stderr.write(f"[context_hook] 状态文件结构异常，已重建 ({path.name})\n")
        return base
    base.update(loaded)
    return base


def save_state(path, state, before=None):
    if before is not None and state == before and path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf8")
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".state-tmp-") as staging:
        tmp = Path(staging) / "state.json"
        with tmp.open("xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)


def _latest_manual_ns(folder, state):
    tag = state.get("handoff_tag")
    if not tag or not folder.is_dir():
        return 0
    times = [p.stat().st_mtime_ns for p in folder.glob("交接-*.md")
             if not TAGGED_RE.match(p.name) and f"- 交接编号：{tag}" in p.read_text("utf8").splitlines()]
    return max(times, default=0)


def refresh_saved_status(state, handoff_path):
    if state.get("status") != "reminded" and not state.get("unhanded_compact"):
        return
    cur_fp = file_fingerprint(handoff_path)
    manual_updated = ("manual_base_ns" in state
                      and _latest_manual_ns(handoff_path.parent, state) > int(state.get("manual_base_ns") or 0))
    if (cur_fp and cur_fp != state.get("baseline_fp", "")) or manual_updated:
        state["status"] = "saved"
        state["unhanded_compact"] = False


def usage_sig(payload, pos, base_used):
    tpath = str(payload.get("transcriptPath") or payload.get("transcript_path") or "")
    return f"{tpath}:{pos}:{base_used}" if pos >= 0 else ""


def is_compaction_drop(last_base, base_used, newer, limit, has_compact):
    if has_compact:
        return True
    if last_base <= 0:
        return False
    lowest = min([base_used, *newer])
    drop_gate = max(int(limit * 0.10), int(last_base * 0.10))
    return (last_base - lowest) >= drop_gate


def sync_usage_window(state, payload, usage, ratio):
    eff_used, base_used, limit, pos, readings, compacts = usage
    if limit <= 0 or pos < 0:
        return False
    if usage_sig(payload, pos, base_used) == state.get("compact_reset_sig", ""):
        return False
    state["compact_reset_sig"] = ""
    last_pos = int(state.get("last_record_pos", -1))
    last_base = int(state.get("last_used", 0))
    newer = [u for r_pos, u, _ in readings if r_pos > last_pos]
    has_compact = any(c_pos > last_pos for c_pos in compacts)
    below = (eff_used / limit) < ratio or any((u / limit) < ratio for u in newer)
    dropped = is_compaction_drop(last_base, base_used, newer, limit, has_compact)
    if dropped and state.get("status") == "reminded":
        state["unhanded_compact"] = True
    if (below or dropped) and (not state.get("unhanded_compact") or state.get("status") == "saved"):
        state["status"] = "ready"
    state["last_used"] = base_used
    state["last_record_pos"] = pos
    return (eff_used / limit) >= ratio


NAME_HINT = (
    "首次新建时把文件名中的项目名换成简短脱敏的中文主题，如“盯盘模块”，"
    "不确定就用项目名。保留交接前缀、客户端和编号。已有文件原名续写。"
)


def handoff_prompt(rel_path, used, limit, ratio):
    pct = round((used / limit) * 100)
    gate = round(ratio * 100)
    rel_posix = rel_path.as_posix()
    return (
        f"当前会话上下文已达 {pct}%（{used}/{limit} tokens，达 {gate}% 交接水位）。"
        f"请将本会话的脱敏接力现场写入 {rel_posix}。{NAME_HINT}"
        "首行用 `# 标题` 概括当前模块或主题，"
        "写明会话角色、分支与目录、已核实结论或改动、未提交文件、已排除方向、未验证项与下一步，"
        "禁含密钥和真实客户资料。完成后简短提示负责人可在同工作区新建对话接力。"
        "注意：钩子不指派正式任务单写入；仅当本会话已是某张开发中任务单的唯一获准写入者时，"
        "才按 AGENTS.md 既有规则维护自身原单，只读咨询或独立审核严禁修改任何业务任务单。"
    )


def post_compact_notice(rel_path):
    return (
        f"【压缩后补交接提示】本会话刚经历上下文压缩，且压缩前尚未保存本轮交接单。"
        f"请先只读核查当前工作区分支、未提交差异与任务现场（切勿凭压缩摘要猜测），"
        f"并将核实后的脱敏接力现场补写到 {rel_path.as_posix()}（首行写 `# 标题`）。{NAME_HINT}"
    )


def mark_reminded(root, slug, state, handoff_path):
    if not state.get("handoff_tag") and not handoff_path.exists():
        state["handoff_tag"] = reserve_tag(handoff_path.parent, slug)
        handoff_path = handoff_path_for(root, slug, state)
    if state.get("status") != "reminded":
        state["status"] = "reminded"
        state["baseline_fp"] = file_fingerprint(handoff_path)
        state["manual_base_ns"] = _latest_manual_ns(handoff_path.parent, state)
    return handoff_path.relative_to(root)


def current_turn_key(client, payload, state, is_stop):
    if client in ("codex", "claude"):
        return str(payload.get("turn_id") or "")
    if not is_stop:
        if state.get("awaiting_agy_cont"):
            state["awaiting_agy_cont"] = False
        elif int(payload.get("invocationNum") or 0) == 0:
            state["agy_turn_seq"] = int(state.get("agy_turn_seq") or 0) + 1
    return f"agy-{int(state.get('agy_turn_seq') or 0)}"


def handle_pre_compact(client, payload, root, slug):
    s_path = root / state_rel(slug)
    state = load_state(s_path)
    handoff_path = handoff_path_for(root, slug, state)
    refresh_saved_status(state, handoff_path)
    _, base_used, _, pos, _, _ = extract_usage(client, payload)
    if state.get("status") != "saved":
        state["unhanded_compact"] = True
        state["baseline_fp"] = file_fingerprint(handoff_path)
        state["manual_base_ns"] = _latest_manual_ns(handoff_path.parent, state)
    state["status"] = "ready"
    state["stop_turn"] = ""
    state["mid_turn"] = ""
    state["last_used"] = 0
    state["compact_reset_sig"] = usage_sig(payload, pos, base_used)
    save_state(s_path, state)
    return {}


def handle_midturn(client, payload, root, slug):
    s_path = root / state_rel(slug)
    state = load_state(s_path)
    before = dict(state) if s_path.is_file() else None
    handoff_path = handoff_path_for(root, slug, state)
    turn_key = current_turn_key(client, payload, state, is_stop=False)
    eff_turn = turn_key or "__noturn__"
    refresh_saved_status(state, handoff_path)
    ratio = threshold_ratio()
    usage = extract_usage(client, payload)
    used, _, limit = usage[0], usage[1], usage[2]
    over = sync_usage_window(state, payload, usage, ratio)
    need_compact_fix = bool(state.get("unhanded_compact"))
    if state.get("mid_turn") == eff_turn or (not over and not need_compact_fix) or state.get("status") == "saved":
        save_state(s_path, state, before)
        return {}
    rel = mark_reminded(root, slug, state, handoff_path)
    state["mid_turn"] = eff_turn
    save_state(s_path, state, before)
    text = handoff_prompt(rel, used, limit, ratio) if over else post_compact_notice(rel)
    if client == "antigravity":
        return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}


def stop_loop_guarded(client, payload, state, turn_key):
    if client == "antigravity":
        reason = str(payload.get("terminationReason") or "NO_TOOL_CALL")
        return bool(payload.get("continuationActive")) or reason not in {"NO_TOOL_CALL", ""}
    if payload.get("stop_hook_active"):
        return True
    return bool(turn_key and state.get("stop_turn") == turn_key)


def handle_stop(client, payload, root, slug):
    s_path = root / state_rel(slug)
    state = load_state(s_path)
    before = dict(state) if s_path.is_file() else None
    handoff_path = handoff_path_for(root, slug, state)
    turn_key = current_turn_key(client, payload, state, is_stop=True)
    if not turn_key and state.get("mid_turn") == "__noturn__":
        state["mid_turn"] = ""
    refresh_saved_status(state, handoff_path)
    ratio = threshold_ratio()
    usage = extract_usage(client, payload)
    used, _, limit = usage[0], usage[1], usage[2]
    over = sync_usage_window(state, payload, usage, ratio)
    need_compact_fix = bool(state.get("unhanded_compact"))
    if stop_loop_guarded(client, payload, state, turn_key) or (not over and not need_compact_fix) or state.get("status") == "saved":
        save_state(s_path, state, before)
        return {}
    rel = mark_reminded(root, slug, state, handoff_path)
    state["stop_turn"] = turn_key
    if client == "antigravity":
        state["mid_turn"] = turn_key
        state["awaiting_agy_cont"] = True
    save_state(s_path, state, before)
    text = handoff_prompt(rel, used, limit, ratio) if over else post_compact_notice(rel)
    return {"decision": "continue" if client == "antigravity" else "block", "reason": text}


def run_pending(root):
    ledger = root / ".agents/scripts/ledger.py"
    if not ledger.is_file():
        return "【台账核对异常】未找到 .agents/scripts/ledger.py，请核查项目脚手架。"
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(ledger), "pending", "--brief"],
            cwd=root,
            capture_output=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"【台账核对异常】运行 ledger.py pending 失败：{exc}"
    output = (result.stdout + result.stderr).decode("utf8", errors="replace").strip()
    if len(output) > MAX_PENDING_CHARS:
        output = (
            f"{output[:MAX_PENDING_CHARS]}\n"
            "…[pending 输出已截断，请在项目根目录运行 ledger.py pending 查看完整输出]"
        )
    if result.returncode != 0:
        detail = output or f"退出码 {result.returncode}"
        return f"【台账核对异常】ledger.py pending 检查未通过，请先核实现场：\n{detail}"
    return output


def collect_valid_handoffs(root):
    folder = root / HANDOFF_DIR_REL
    if not folder.is_dir():
        return []
    valid = []
    for path in folder.glob("交接-*.md"):
        if file_fingerprint(path):
            valid.append(path)
    return sorted(valid, key=lambda p: p.stat().st_mtime_ns, reverse=True)


def handle_session_start(client, payload, root, slug):
    s_path = root / state_rel(slug)
    state = load_state(s_path)
    before = dict(state) if s_path.is_file() else None
    own_path = handoff_path_for(root, slug, state)
    refresh_saved_status(state, own_path)
    parts = []
    if state.get("unhanded_compact"):
        rel = mark_reminded(root, slug, state, own_path)
        parts.append(post_compact_notice(rel))
    elif str(payload.get("source") or "") == "compact":
        parts.append("【压缩后核查提示】本会话刚完成上下文压缩，继续操作前请核对下方现场与工作区代码差异。")
    save_state(s_path, state, before)
    pending_text = run_pending(root)
    if pending_text:
        parts.append(f"一、底线和未完任务（ledger.py pending）\n{pending_text}")
    handoff_section = build_handoff_section(root, own_path, collect_valid_handoffs(root))
    if handoff_section:
        parts.append(handoff_section)
    if not parts:
        return {}
    context = "【V8.1 开工简报】\n\n" + "\n\n".join(parts)
    return session_context(client, context)


def session_context(client, context):
    if client == "antigravity":
        return {"injectSteps": [{"systemMessage": {"systemMessage": context}}]}
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}


def handle_event(payload, root=PROJECT_ROOT):
    if not isinstance(payload, dict) or not is_business_project(root):
        return {}
    client = detect_client(payload)
    slug = session_slug(client, payload)
    event = str(payload.get("hookEventName") or payload.get("hook_event_name") or "")
    if event == "PreToolUse":
        try:
            return handle_pre_tool_use(client, payload, root, slug)
        except (OSError, ValueError, TypeError) as exc:
            return deny(f"命令授权核对失败，已拦截：{exc}")
    hint = start_hint(root)
    if hint:
        return session_context(client, hint) if event == "SessionStart" else {}
    if event == "UserPromptSubmit" and client in ("codex", "claude"):
        return confirm(root, slug, payload)
    if event == "SessionStart":
        return handle_session_start(client, payload, root, slug)
    if event == "PreCompact":
        return handle_pre_compact(client, payload, root, slug)
    if event in {"PostToolUse", "PreInvocation"}:
        return handle_midturn(client, payload, root, slug)
    if event == "Stop":
        return handle_stop(client, payload, root, slug)
    return {}


def main():
    raw = sys.stdin.read()
    if raw.strip():
        payload = parse_json_obj(raw)
        if payload is None:
            sys.stderr.write("[context_hook] 输入 JSON 无法解析，已跳过本次钩子。\n")
            sys.stdout.write("{}\n")
            return
    else:
        payload = {}
    result = handle_event(payload, PROJECT_ROOT)
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        sys.stderr.write(f"[context_hook] 执行异常：{exc}\n")
        sys.stdout.write("{}\n")
