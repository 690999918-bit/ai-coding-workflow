"""只读送审索引：验收、范围、暂存差异索引，不输出源码或历史对话。"""
import argparse
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ACTIVE_DIR, ProjectNotFound, find_root, load_config, start_hint
from secret_scan import scan_text
from staging import review_version
from task_card import find_card, card_problems
import delivery


def packet(root, cfg, key):
    card = find_card(root, key)
    if card is None or card.path.parent != root / ACTIVE_DIR:
        raise ValueError("找不到在途任务单")
    if card.status != "待审核" or card.meta.get("风险") not in ("中", "高"):
        raise ValueError("仅中高风险、待审核任务生成送审索引；先完成自查")
    if card_problems(card, require_evidence=True):
        raise ValueError("验收证据或任务状态不完整，请先核对任务单")
    changes = delivery.clean_scope(root, card)
    delivery.verify(root, cfg, card, changes=changes)
    lines = [f"送审索引 {key} | 风险 {card.meta['风险']} | {card.title}", "目标与验收："]
    for i, item in enumerate(card.acceptance(), 1):
        lines.append(f"{i}. {item['text']} | 证据：{item['evidence']}")
    lines.append("V8 验收指纹（审核命令 --version）：" + card.meta["验收指纹"])
    lines.append("真实测试记录：" + card.meta["测试记录"])
    lines.append("开发会话：" + card.meta["开发会话"])
    lines.append("范围和限制：")
    lines.extend(card.sections.get("范围和限制", []) or ["未填，核对实际需求"])
    lines.append("规则：规则/05-复审与多AI.md；按风险补读 03 或 04，必要时继续查证。")
    files = delivery.material(changes)
    if not files:
        raise ValueError("没有本次暂存业务差异，重新 finish 后送审")
    if review_version(root, cfg, changes=changes) != card.meta.get("送审版本", ""):
        raise ValueError("受保护路径版本已变，重新 finish 后送审")
    digest = hashlib.sha256()
    for name, info in sorted(files.items()):
        digest.update(name.encode("utf8") + b"\0" + info + b"\0")
    lines.append("暂存差异指纹（索引证据）：" + digest.hexdigest())
    lines.append(f"暂存文件（{len(files)} 个，最多列 30 个）：")
    lines.extend(f"- {name}" for name in sorted(files)[:30])
    if len(files) > 30:
        lines.append("列表已截断，先运行 git diff --cached --name-status 查全。")
    lines.append("业务工作区已核对；只审本任务。按已核实文件运行 git diff --cached -- <路径>，必要时读关联调用与测试。")
    lines.append("审核只答：验收是否满足、是否有必须修复的风险。仅索引或自报证据不足以通过。")
    output = "\n".join(lines)
    if scan_text("review-packet.txt", output, cfg):
        raise ValueError("材料疑似含凭据或禁词，先脱敏后生成")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("key")
    args = parser.parse_args()
    try:
        root = find_root()
        cfg = load_config(root)
        hint = start_hint(root)
        if hint:
            raise ValueError(hint)
        print(packet(root, cfg, args.key))
    except (ValueError, OSError, ProjectNotFound) as exc:
        print(f"不能生成送审索引：{exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
