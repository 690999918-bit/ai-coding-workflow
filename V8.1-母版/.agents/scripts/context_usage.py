"""解析三端（Codex / 反重力 / Claude Code）的用量记录，不读取任务资料。"""

import json
import os
from pathlib import Path

CODEX_LAG_TYPES = {"custom_tool_call_output", "function_call_output", "message"}


def env_int(name, default=0):
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else default


def parse_json_obj(text):
    stripped = (text or "").strip()
    if not stripped.startswith("{"):
        return None
    try:
        obj = json.loads(stripped)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def read_tail_rows(transcript_path, max_bytes=524288):
    if not transcript_path or not Path(transcript_path).is_file():
        return []
    target = Path(transcript_path)
    size = target.stat().st_size
    offset = max(0, size - max_bytes)
    with target.open("rb") as stream:
        stream.seek(offset)
        chunk = stream.read()
    raw_lines = chunk.split(b"\n")
    pos = offset
    if offset > 0 and raw_lines:
        pos += len(raw_lines[0]) + 1
        raw_lines = raw_lines[1:]
    rows = []
    for raw in raw_lines:
        line_pos = pos
        pos += len(raw) + 1
        obj = parse_json_obj(raw.decode("utf8", errors="replace"))
        if obj is not None:
            rows.append((line_pos, len(raw), obj))
    return rows


def codex_row_usage(obj, override):
    if obj.get("type") != "event_msg":
        return None
    payload = obj.get("payload") or {}
    if payload.get("type") != "token_count":
        return None
    info = payload.get("info") or {}
    used = int(((info.get("last_token_usage") or {}).get("total_tokens")) or 0)
    if used <= 0:
        return None
    limit = override or int(info.get("model_context_window") or 258400)
    return used, limit


def codex_row_lag(raw_len, obj):
    if obj.get("type") != "response_item":
        return 0
    ptype = str((obj.get("payload") or {}).get("type") or "")
    return raw_len if ptype in CODEX_LAG_TYPES else 0


MEDIUM_WINDOW_MARKS = ("claude", "gpt-", "o1", "o3", "o4", "deepseek", "qwen", "kimi")


def antigravity_limit(model_name, override):
    if override:
        return override
    low = model_name.lower()
    return 200000 if any(mark in low for mark in MEDIUM_WINDOW_MARKS) else 1000000


def agy_row_usage(obj, fallback_model, override):
    if "input_tokens" not in obj:
        return None
    used = (
        int(obj.get("input_tokens") or 0)
        + int(obj.get("cache_read_tokens") or 0)
        + int(obj.get("output_tokens") or 0)
    )
    if used <= 0:
        return None
    model_name = str(obj.get("model") or fallback_model or "")
    return used, antigravity_limit(model_name, override)


def agy_row_lag(obj):
    if obj.get("type") not in {"GENERIC", "USER_INPUT"}:
        return 0
    return len(str(obj.get("content") or ""))


def claude_limit(model_name, override):
    if override:
        return override
    low = (model_name or "").lower()
    return 1000000 if ("1m" in low or "[1m]" in low) else 200000


def claude_row_usage(obj, fallback_model, override):
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return None
    usage = msg.get("usage")
    if not isinstance(usage, dict) or "input_tokens" not in usage:
        return None
    used = (
        int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_creation_input_tokens") or 0)
        + int(usage.get("cache_read_input_tokens") or 0)
        + int(usage.get("output_tokens") or 0)
    )
    if used <= 0:
        return None
    model_name = str(msg.get("model") or obj.get("model") or fallback_model or "")
    return used, claude_limit(model_name, override)


def claude_row_lag(raw_len, obj):
    return raw_len if obj.get("type") in {"user", "assistant"} else 0


def row_is_compact(obj):
    otype = str(obj.get("type") or "").lower()
    subtype = str(obj.get("subtype") or "").lower()
    payload = obj.get("payload")
    ptype = str(payload.get("type") or "").lower() if isinstance(payload, dict) else ""
    return (
        otype in {"compacted", "compact", "context_compacted"}
        or "compact" in subtype
        or "compact" in ptype
    )


def _parse_client_row(client, raw_len, obj, fallback_model, override):
    if client == "antigravity":
        return agy_row_usage(obj, fallback_model, override), agy_row_lag(obj)
    if client == "claude":
        return claude_row_usage(obj, fallback_model, override), claude_row_lag(raw_len, obj)
    return codex_row_usage(obj, override), codex_row_lag(raw_len, obj)


def extract_usage(client, payload):
    override = env_int("V8_CONTEXT_LIMIT") or env_int(f"V{7}_CONTEXT_LIMIT") or env_int("V6_CONTEXT_LIMIT")
    key = "transcriptPath" if client == "antigravity" else "transcript_path"
    rows = read_tail_rows(payload.get(key))
    fallback_model = str(payload.get("modelName") or payload.get("model") or "")
    readings = []
    compacts = []
    lag_chars = 0
    for pos, raw_len, obj in rows:
        if row_is_compact(obj):
            compacts.append(pos)
        parsed, row_lag = _parse_client_row(client, raw_len, obj, fallback_model, override)
        if parsed is not None:
            readings.append((pos, parsed[0], parsed[1]))
            lag_chars = 0
            continue
        lag_chars += row_lag
    if client in ("codex", "claude") and not lag_chars and "tool_response" in payload:
        lag_chars = len(json.dumps(payload["tool_response"], ensure_ascii=False))
    if not readings:
        return 0, 0, 0, -1, [], compacts
    pos, base_used, limit = readings[-1]
    extra = (lag_chars // 4) if lag_chars >= 2000 else 0
    return base_used + extra, base_used, limit, pos, readings, compacts
