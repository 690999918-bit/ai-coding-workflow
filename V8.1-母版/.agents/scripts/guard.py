"""事前安全门禁：精准拦截绕过检查、未授权推送、毁灭性删改，消除提交说明误伤。"""

import re

from approval import deny, request_once
from common import start_hint

MSG_ARG_RE = re.compile(
    r"""(?i)(-[a-z]*m|--message)(\s+|=)(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
)
CONT_RE = re.compile(r"(?:\\|`)\r?\n\s*")

DENY_RULES = (
    ("禁止绕过门禁提交或推送", re.compile(
        r"(?i)\bgit\b[^\n;|&]*(?:"
        r"-c\s+['\"]?core\.hookspath\s*=|"
        r"\b(?:commit|merge|cherry-pick)\b[^\n;|&]*(?:--no-verify|\s-[a-z]*n[a-z]*\b)|"
        r"\bpush\b[^\n;|&]*--no-verify\b)"
    )),
)

ASK_RULES = (
    ("远程推送须负责人单独批准", re.compile(r"(?i)\bgit\b[^\n;|&]*\bpush\b")),
    ("丢弃未提交改动（reset --hard / clean -f / checkout .）须负责人确认",
     re.compile(r"(?i)\bgit\b[^\n;|&]*(?:\breset\b[^\n;|&]*--hard|"
                r"\bclean\b[^\n;|&]*(?:-[a-z]*f|--force)\b|"
                r"\b(?:checkout|restore)\b[^\n;|&]*(?:--\s+)?\.(?:\s|$))")),
    ("递归或批量强删目录/文件须负责人确认",
     re.compile(r"(?i)(?:\brm\b[^\n;|&]*(?:-[a-z]*(?:rf|fr)\b|-[a-z]*r\b[^\n;|&]*-[a-z]*f\b|"
                r"-[a-z]*f\b[^\n;|&]*-[a-z]*r\b|--recursive\b)|"
                r"\b(?:Remove-Item|ri|del|erase|rmdir|rd)\b[^\n;|&]*-(?:Recurse|r|Force|fo)\b|"
                r"\b(?:rmdir|rd)\s+/s\b|\bdel\s+/[fqs]\b|\bshutil\.rmtree\s*\()")),
    ("删表或清空数据库须负责人确认", re.compile(r"(?i)\b(?:DROP\s+(?:TABLE|DATABASE)|TRUNCATE\s+TABLE)\b")),
)


def normalize_command(raw_cmd):
    """合并跨行续行符，并剥离 git -m 引号内的纯文本说明，防止把说明文字误判为命令参数。"""
    collapsed = CONT_RE.sub(" ", str(raw_cmd or "")).strip()
    return MSG_ARG_RE.sub(r"\1", collapsed)


def extract_command(payload):
    call = payload.get("toolCall") or payload.get("tool_input") or {}
    args = call.get("args") if isinstance(call.get("args"), dict) else call
    return str(args.get("CommandLine") or args.get("command") or args.get("cmd") or "")


def handle_pre_tool_use(client, payload, root, slug):
    """PreToolUse 事前拦截：绕过直接拒绝，危险命令按客户端单独确认。"""
    raw_cmd = extract_command(payload)
    cmd = normalize_command(raw_cmd)
    if not cmd:
        return {"decision": "ask"} if client == "antigravity" else {}
    for reason, pattern in DENY_RULES:
        if pattern.search(cmd):
            msg = f"【V8.0 门禁硬拦】{reason}，请修复检查报错后再正常提交。"
            if client == "antigravity":
                return {"decision": "deny", "reason": msg}
            return deny(msg)
    for reason, pattern in ASK_RULES:
        if pattern.search(cmd):
            msg = f"【V8.0 红线确认】{reason}"
            if start_hint(root):
                msg = "项目尚未就绪，暂不允许此操作。"
                return {"decision": "deny", "reason": msg} if client == "antigravity" else deny(msg)
            if client == "antigravity":
                return {"decision": "force_ask", "reason": msg}
            return request_once(root, slug, payload, raw_cmd, msg)
    return {"decision": "ask"} if client == "antigravity" else {}
