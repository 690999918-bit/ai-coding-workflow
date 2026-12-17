"""V8 交付门禁：绑定真实暂存快照、测试运行、独立复审与中文验收。"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from common import ACTIVE_DIR, ARCHIVE_DIR, CODE_DIR, ProjectNotFound, find_root, load_config, start_hint
from staging import _git, _protected, _unstaged, index_changes
from task_card import Card, card_problems, find_card
from risk import sensitive_path

LEVEL = {"低": 0, "中": 1, "高": 2}
RECEIPT_FIELDS = ("验证版本", "验收指纹", "测试记录", "测试输出摘要", "测试统计", "复审指纹", "复审会话", "复审", "送审版本")
HEX = re.compile(r"[0-9a-f]{64}\Z")


def task_path(name):
    return (name.startswith((ACTIVE_DIR + "/", ARCHIVE_DIR + "/"))
            and Path(name).name.startswith("任务单-") and name.endswith(".md"))


def material(changes):
    return {name: info for name, info in changes.items() if not task_path(name)}


def snapshot(root):
    if not (root / ".git").exists():
        raise ValueError("V8 交付需要 Git 快照；由 AI 初始化仓库并配置钩子，不要求负责人操作。")
    if Path(_git(root, "rev-parse", "--show-toplevel").decode("utf8").strip()).resolve() != root.resolve():
        raise ValueError("Git 根目录不一致，停止交付。")
    rows = _git(root, "ls-files", "--stage", "-z").split(b"\0")
    digest = hashlib.sha256()
    for row in rows:
        if not row:
            continue
        meta, name = row.split(b"\t", 1)
        if meta.startswith((b"120000 ", b"160000 ")):
            raise ValueError("暂存快照含符号链接或子模块，先由 AI 核对独立验证方案。")
        if not meta.endswith(b" 0"):
            raise ValueError("暂存区有未解决的合并冲突。")
        if not task_path(name.decode("utf8")):
            digest.update(row + b"\0")
    return digest.hexdigest()


def clean_scope(root, card=None):
    """严格单任务交付：拒绝未暂存业务差异及其他任务单的暂存修改。"""
    snapshot(root)
    changes = index_changes(root)
    pending = _unstaged(root) | set(_git(root, "ls-files", "--others", "--exclude-standard", "-z").decode("utf8").split("\0"))
    pending = sorted(p for p in pending if p and not task_path(p))
    if pending:
        raise ValueError(f"存在未暂存内容：{pending[0]}；先核对是否本任务，不能替其他任务暂存。")
    if card:
        own = card.path.relative_to(root).as_posix()
        others = [p for p in changes if task_path(p) and p != own]
        if others:
            raise ValueError(f"暂存区含其他任务单：{others[0]}；请分开交付。")
    return changes


def _renamed_old_paths(root):
    """识别纯文件改名（R），避免普通改名被当成高风险删除误杀。"""
    if root is None or not (root / ".git").exists():
        return set()
    try:
        tokens = _git(root, "diff", "--cached", "--find-renames", "--name-status", "-z").split(b"\0")
    except ValueError:
        return set()
    renamed, idx = set(), 0
    while idx < len(tokens) and tokens[idx]:
        status = tokens[idx].decode("utf8", errors="replace")
        if status.startswith(("R", "C")) and idx + 2 < len(tokens):
            if status.startswith("R"):
                renamed.add(tokens[idx + 1].decode("utf8", errors="replace"))
            idx += 3
        else:
            idx += 2
    return renamed


def _is_high_risk_delete(name):
    """删除生产代码（非测试、非文档）仍视为高风险；普通文档/测试删除不再误杀。"""
    if not name.startswith(CODE_DIR + "/"):
        return False
    parts = name.split("/")[2:]
    if not parts or parts[0] in ("tests", "docs", "scripts"):
        return False
    return Path(name).suffix.lower() not in {".md", ".txt"}


def minimum_risk(cfg, changes, root=None):
    names = list(material(changes))
    if _protected(cfg, names):
        return "高"
    renamed = _renamed_old_paths(root) if any(changes[n].endswith(b" D") for n in names) else set()
    for name in names:
        is_base = (name.startswith((".agents/", ".codex/", ".claude/", "规则/", ".github/"))
                   or name in ("AGENTS.md", "GEMINI.md", "CLAUDE.md", "VERSION", ".gitignore"))
        is_risky_del = changes[name].endswith(b" D") and name not in renamed and _is_high_risk_delete(name)
        if is_base or sensitive_path(name) or is_risky_del:
            return "高"
    modules = set()
    for name in names:
        if not name.startswith(CODE_DIR + "/"):
            continue
        parts = name.split("/")[2:]
        if parts[0] in ("tests", "docs", "scripts"):
            continue
        if len(parts) >= 4 and parts[:2] == ["backend", "modules"]:
            modules.add("backend/modules/" + parts[2])
        elif len(parts) >= 3 and parts[0] == "src":
            modules.add("src/" + parts[1])
        else:
            modules.add(parts[0] if len(parts) > 1 else "root")
    if len(modules) > 1 or len(names) >= 8 or any("当前有效业务规则" in p or "禁止恢复" in p or "公共字段" in p for p in names):
        return "中"
    return "低"


def scope_hash(card):
    data = [card.key, card.title, card.meta.get("风险"), card.meta.get("开发会话"),
            card.acceptance(), card.sections.get("范围和限制", [])]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf8")).hexdigest()


def fingerprint(card, version):
    return hashlib.sha256((version + scope_hash(card)).encode("ascii")).hexdigest()


def clear_receipt(card):
    for field in RECEIPT_FIELDS:
        card.meta.pop(field, None)


def prepare(root, cfg, card):
    changes = clean_scope(root, card)
    if not material(changes):
        raise ValueError("没有本次暂存改动；咨询不用交付，已提交的旧任务不能冒充新任务。")
    if not card.meta.get("开发会话"):
        raise ValueError("任务缺开发会话标识；用 ledger.py developer 编号 会话标识 补登记。")
    floor = minimum_risk(cfg, changes, root)
    old = card.meta.get("风险", "低")
    if LEVEL[floor] > LEVEL[old]:
        card.set_meta("风险", floor)
        print(f"程序将最低风险从{old}提高为{floor}，不能自行降级。")
    if not cfg.get("check_cmd", "").strip():
        raise ValueError("尚未配置真实项目验证命令，不能交付；由 AI 配置适合本项目的测试，再重新收尾。")
    command = cfg["check_cmd"].strip()
    if re.fullmatch(r"(?:true|echo(?:\s+.*)?|git\s+--version|python(?:3(?:\.\d+)?)?\s+--version)", command, re.I):
        raise ValueError("验证命令只是空操作或版本查询，不能证明业务功能。")
    clear_receipt(card)
    return snapshot(root)


def record(card, version, receipt):
    from datetime import datetime, timezone
    card.set_meta("验证版本", version)
    card.set_meta("验收指纹", fingerprint(card, version))
    card.set_meta("测试记录", "暂存快照实际运行成功（退出码 0） · " + datetime.now(timezone.utc).isoformat(timespec="seconds"))
    if receipt.get("exit_code") != 0 or not HEX.fullmatch(receipt.get("sha256", "")):
        raise ValueError("缺少实际测试进程的执行证据，拒绝保存通过记录。")
    card.set_meta("测试输出摘要", receipt["sha256"])
    card.set_meta("测试统计", receipt.get("summary") or "命令未输出可识别的测试数量；不能推断测试覆盖率。")


def verify(root, cfg, card, reviewed=False, changes=None):
    """不将自报验收文字当作真实测试；校验实际程序记录与当前 Git 版本。"""
    version = snapshot(root)
    if card.meta.get("验证版本") != version or card.meta.get("验收指纹") != fingerprint(card, version):
        raise ValueError("代码、范围、验收证据或风险已变（或没有 V8 验证记录），重新 finish。")
    if not cfg.get("check_cmd", "").strip() or not card.meta.get("测试记录", "").startswith("暂存快照实际运行成功（退出码 0）"):
        raise ValueError("缺少真实测试执行记录，不能交付。")
    if not HEX.fullmatch(card.meta.get("测试输出摘要", "")):
        raise ValueError("缺少测试输出摘要指纹。")
    if LEVEL.get(card.meta.get("风险"), -1) < LEVEL[minimum_risk(cfg, changes if changes is not None else index_changes(root), root)]:
        raise ValueError("风险低于程序最低要求，重新收尾并独立复审。")
    if card_problems(card, require_evidence=True):
        raise ValueError("验收项或任务记录不完整。")
    if reviewed and card.meta.get("风险") in ("中", "高"):
        reviewer = card.meta.get("复审会话", "")
        if (not reviewer or reviewer == card.meta.get("开发会话") or not card.meta.get("复审", "").startswith("通过：")
                or card.meta.get("复审指纹") != card.meta.get("验收指纹")):
            raise ValueError("独立复审缺失、会话相同或版本已失效。")
    return version


def staged_gate(root, cfg, changes, key=None):
    """实际 Git 门禁：读取 index 中的任务单，不接受未暂存记录。"""
    if not material(changes):
        return []
    try:
        names = [name for name, info in changes.items() if name.startswith(ACTIVE_DIR + "/")
                 and task_path(name) and not info.endswith(b" D")]
        if len(names) != 1 or sum(task_path(n) for n in changes) != 1:
            raise ValueError("每次交付必须且只能暂存一张本次在途任务单。")
        name = names[0]
        card = Card(root / name, _git(root, "show", ":" + name).decode("utf8"))
        if key and key != card.key:
            raise ValueError("提交编号与本次交付任务编号不一致。")
        if card.status != "待验收" or name in _unstaged(root):
            raise ValueError("任务单必须已通过技术检查且为待验收，暂存最新版。")
        clean_scope(root, card)
        verify(root, cfg, card, reviewed=True, changes=changes)
    except (ValueError, OSError) as exc:
        return [("V8交付门禁", key or "Git", str(exc))]
    return []


def report_text(root, cfg, card):
    lines = [f"# 中文验收报告｜{card.title}", f"任务：{card.key}；当前状态：{card.status}；风险：{card.meta.get('风险', '未知')}"]
    try:
        clean_scope(root, card)
        verify(root, cfg, card, reviewed=True)
        ready = card.status in ("待验收", "已归档")
        lines.append("技术结论：程序记录及版本校验通过，可以体验验收。" if ready else "技术结论：未到交付状态。")
    except (ValueError, OSError) as exc:
        ready = False
        lines.append(f"技术结论：尚不能交付。原因：{exc}")
    lines += ["", "## 请体验以下功能（不用看代码）"]
    for i, item in enumerate(card.acceptance(), 1):
        lines.append(f"{i}. {item['text']}｜{'有开发验证记录' if item['checked'] and item['evidence'] else '尚未提供验证记录'}：{item['evidence'] or '无'}")
    lines += ["", "## 技术检查记录", card.meta.get("测试记录", "未执行或未登记"),
              "测试统计：" + card.meta.get("测试统计", "无"),
              "独立复审：" + (card.meta.get("复审", "") or ("低风险无需独立复审" if card.meta.get("风险") == "低" else "尚未完成")),
              "验证指纹：" + (card.meta.get("验收指纹", "") or "无"),
              "说明：测试成功只代表实际配置的命令成功，不代表无缺陷；复审会话标识由客户端/操作者提供，未做密码学身份认证。",
              "未覆盖的场景、实际运行限制及上线风险由开发 AI 明示；代码回退不代表外部数据可恢复。",
              "负责人只需确认实际体验，或描述不满意之处。" + (f" 满意后回复：确认验收 {card.key}。" if ready and card.status != "已归档" else " 暂不要求确认。")]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["report"])
    parser.add_argument("key")
    args = parser.parse_args()
    try:
        root = find_root()
        if start_hint(root):
            raise ValueError(start_hint(root))
        card = find_card(root, args.key)
        if card is None:
            raise ValueError("找不到任务单。")
        print(report_text(root, load_config(root), card))
        return 0
    except (ValueError, OSError, ProjectNotFound) as exc:
        print(f"无法生成报告：{exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
