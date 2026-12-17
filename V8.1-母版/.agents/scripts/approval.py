"""Codex 危险命令只由用户消息确认。状态只保存摘要，原子改名确保一次消费。"""

import hashlib
import os
import re
import time
from pathlib import Path

from common import HANDOFF_DIR

TTL_SECONDS = 600


def _location(root, slug):
    return root / HANDOFF_DIR / ".确认" / slug


def _stamp_ns(path):
    return int(path.name.split("-", 1)[0])


def _prune_stale(folder):
    """清理已消费或超过有效期的旧确认记录，防止目录无限堆积。"""
    if not folder.is_dir():
        return
    now = time.time_ns()
    for path in folder.glob("*.*"):
        if not re.fullmatch(r"\d+-[a-f0-9]{8}-[a-f0-9]{64}", path.stem):
            continue
        expired = (now - _stamp_ns(path)) >= TTL_SECONDS * 10**9
        if path.suffix == ".used" or expired:
            path.unlink(missing_ok=True)


def _current(folder, status):
    if not folder.is_dir():
        return None
    files = [p for p in folder.glob("*.*") if re.fullmatch(r"\d+-[a-f0-9]{8}-[a-f0-9]{64}", p.stem)]
    if not files:
        return None
    latest = max(files, key=_stamp_ns)
    age = time.time_ns() - _stamp_ns(latest)
    if latest.suffix == status and 0 <= age < TTL_SECONDS * 10**9:
        return latest
    return None


def _transition(path, suffix):
    try:
        path.rename(path.with_suffix(suffix))
    except FileNotFoundError:
        return False
    return True


def confirm(root, slug, payload):
    """仅匹配完整的确认消息，普通对话不会产生授权。"""
    prompt = str(payload.get("prompt") or "").strip()
    match = re.fullmatch(r"确认执行 ([0-9a-f]{8})", prompt)
    folder = _location(root, slug)
    ready = _current(folder, ".ready")
    if ready:
        _transition(ready, ".used")
    if not match:
        return {}
    pending = _current(folder, ".pending")
    ok = pending and pending.stem.split("-")[1] == match[1] and _transition(pending, ".ready")
    message = "只可原样重试已确认的那条命令一次。" if ok else "确认编号无效或已过期，未授权。"
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": message}}


def deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def request_once(root, slug, payload, command, reason):
    """同会话最新请求有效，匹配原始命令和所在目录，失败也消耗授权。"""
    if not payload.get("session_id"):
        return deny("缺会话编号，无法核实授权。")
    folder = _location(root, slug)
    cwd = Path(payload.get("cwd") or Path.cwd()).resolve()
    digest = hashlib.sha256(f"{cwd}\0{command}".encode()).hexdigest()
    ready = _current(folder, ".ready")
    if ready and ready.stem.endswith("-" + digest) and _transition(ready, ".used"):
        _prune_stale(folder)
        return {}
    folder.mkdir(parents=True, exist_ok=True)
    _prune_stale(folder)
    code = os.urandom(4).hex()
    (folder / f"{time.time_ns()}-{code}-{digest}.pending").touch(exist_ok=False)
    return deny(f"{reason}。先向负责人说明目录、原命令和影响，脱敏展示。"
                f"仅负责人在本会话 10 分钟内单独回复「确认执行 {code}」后可原样重试一次。")
