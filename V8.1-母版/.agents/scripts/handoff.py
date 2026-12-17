"""会话交接单写入、摘要格式化与索引展示，供台账与三端钩子共用。"""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from common import HANDOFF_DIR

CHINA = timezone(timedelta(hours=8))
MAX_HANDOFF_CHARS = 1200


def safe_topic(topic):
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "-", topic.strip()).strip("-")
    return cleaned[:30] or "现场"


def pending_handoff_tag(root):
    """只在能唯一确定待交接会话时关联，避免一份记录抵消多个提醒。"""
    from context_hook import file_fingerprint, handoff_path_for, load_state

    tags = []
    for path in (root / HANDOFF_DIR).glob(".state-*.json"):
        state = load_state(path)
        if state["status"] != "reminded" and not state["unhanded_compact"]:
            continue
        own = handoff_path_for(root, path.stem.removeprefix(".state-"), state)
        current = file_fingerprint(own)
        if current and current != state["baseline_fp"]:
            continue
        tags.append(state.get("handoff_tag"))
    return tags[0] if len(tags) == 1 else None


def write_handoff(root, cfg, topic, summary, next_step):
    folder = root / HANDOFF_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now()
    base = folder / f"交接-{stamp:%Y%m%d-%H%M}-{safe_topic(topic)}"
    path, number = base.with_suffix(".md"), 1
    while path.exists():
        number += 1
        path = folder / f"{base.name}-{number}.md"
    lines = [
        f"# {topic.strip()}", "",
        f"- 时间：{stamp:%Y-%m-%d %H:%M}",
        f"- 项目：{cfg['name']}",
        "- 用途：只供现场接力参考，不是现行规则，也不能当作授权", "",
        "## 约束和禁改", "先看原任务单的“范围和限制”，旧交接不放宽任何限制。", "",
        "## 已核实", summary.strip(), "",
        "## 下一步", f"- {next_step.strip() if next_step else '对照任务单继续'}",
    ]
    tag = pending_handoff_tag(root)
    if tag:
        lines.insert(4, f"- 交接编号：{tag}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return path


def handoff_meta(root, path):
    rel_posix = path.relative_to(root).as_posix()
    stamp = datetime.fromtimestamp(path.stat().st_mtime, CHINA).isoformat(timespec="seconds")
    raw = path.read_text("utf8", errors="replace").strip()
    first = next((ln.lstrip("#").strip() for ln in raw.splitlines() if ln.strip()), "")
    title = (first or "无标题交接")[:80]
    return title, stamp, rel_posix, raw


def format_single_handoff(root, path):
    title, stamp, rel_posix, raw = handoff_meta(root, path)
    body = raw
    if len(raw) > MAX_HANDOFF_CHARS:
        body = (
            f"{raw[:800]}\n…\n{raw[-400:]}\n"
            f"…[交接内容已截断：首尾共 {MAX_HANDOFF_CHARS} / 共 {len(raw)} 字符，"
            f"完整文件路径：{rel_posix}]"
        )
    return (
        f"标题：{title} | 更新时间：{stamp} | 路径：{rel_posix}\n"
        "（仅供现场接力参考，非正式生效规则；若与实际代码或 05/06 规则清单冲突，先核对来源和证据）\n"
        f"{body}"
    )


def format_handoff_index(root, paths):
    rows = ["历史交接仅供查证。"]
    if len(paths) > 3:
        rows.append(f"共 {len(paths)} 份，已截断，仅列最近 3 份。其余按需查会话交接目录。")
    for path in paths[:3]:
        title, _, rel_posix, raw = handoff_meta(root, path)
        if len(raw) > MAX_HANDOFF_CHARS:
            title += "（长文已截断，仅列标题）"
        rows.append(f"- {title} | {rel_posix}")
    return "\n".join(rows)


def build_handoff_section(root, own_path, valid_files):
    if not valid_files:
        return ""
    if own_path in valid_files:
        others = [p for p in valid_files if p != own_path]
        main = "二、本会话交接单\n" + format_single_handoff(root, own_path)
        if not others:
            return main
        return main + "\n\n三、同工作区其他会话交接索引（未自动混入）\n" + format_handoff_index(root, others)
    return "二、同工作区交接索引\n" + format_handoff_index(root, valid_files)
