"""V8.1 任务单、进度、验收、归档与接力命令行。

在项目根目录运行：python -B -X utf8 .agents/scripts/ledger.py <子命令>
子命令：pending / new / finish / progress / evidence / risk / review / set / archive / resume / pause / handoff
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (ACTIVE_DIR, ARCHIVE_DIR, MEMORY, ProjectNotFound,
                    find_root, load_config, rel, start_hint)
from handoff import write_handoff
from staging import review_version
import delivery
from task_card import (RISKS, STATUSES, CardNumberError, active_cards, card_paths,
                       card_problems, duplicate_problems, find_card, new_card)


def _read_bullets(path):
    if not path.is_file():
        return []
    rows = [line.strip()[2:].strip() for line in path.read_text("utf8").splitlines()
            if line.strip().startswith("- ")]
    return [row for row in rows if not row.startswith(("（暂无", "示例写法", "待填", "已失效"))]


def pending_text(root, cfg, brief=False):
    truncated = False

    def fit(value, size):
        nonlocal truncated
        if not brief or len(value) <= size:
            return value
        truncated = True
        return value[:size - 1] + "…"

    lines = [fit(f"项目 {cfg['name']}（{cfg['slug']}）", 80)]
    specs = (("底线", "01-项目底线与避坑记录.md", 12), ("禁恢复", "03-已取消与禁止恢复.md", 12),
             ("现行", "02-当前有效业务规则.md", 8))
    for label, filename, cap in specs:
        bullets = _read_bullets(root / MEMORY / filename)
        if not bullets:
            continue
        shown = bullets[:cap] if brief else bullets
        more = f"（另有 {len(bullets) - cap} 条，用 ledger.py pending 或 locate.py 查全）" if brief and len(bullets) > cap else ""
        lines.append(label + "：" + fit("；".join(shown) + more, 180))
    cards = sorted(active_cards(root), key=lambda c: (c.path.stat().st_mtime_ns, c.key), reverse=True)
    lines.append(f"未完任务 {len(cards)} 件")
    for card in cards[:3] if brief else cards:
        progress = [row for row in card.sections.get("进度和证据", []) if row.strip()]
        title = fit(card.title, 54)
        step = fit(card.next_step() or "未填", 60)
        lines.append(f"{card.key}｜{card.status}｜{title}｜下一步：{step}")
        if len(progress) > 1:
            latest = progress[-1][2:]
            lines.append("最近：" + fit(latest, 92))
    if truncated:
        lines.append("简报已截断，用 ledger.py pending 查看完整规则，resume 编号 查看原单。")
    if brief and len(cards) > 3:
        lines.append(f"另有 {len(cards) - 3} 件，接手前用 ledger.py pending 查全。")
    return "\n".join(lines)


def cmd_new(root, args):
    if not args.developer:
        from uuid import uuid4
        args.developer = "dev-" + uuid4().hex[:16]
    card = new_card(root, args.title, args.goal, args.risk or "低")
    if args.developer:
        card.set_meta("开发会话", " ".join(args.developer.split()))
        card.save()
        print("开发会话：" + card.meta["开发会话"])
    print(f"已建单 {card.key}：{rel(root, card.path)}")
    print(f"风险{card.meta['风险']}，收尾用 ledger.py finish {card.key} 按序附实测证据")
    return 0


def load_active(root, key):
    card = find_card(root, key)
    if card is None:
        print(f"找不到任务单：{key}")
        return None
    if card.path.parent.resolve() != (root / ACTIVE_DIR).resolve():
        print(f"任务单 {key} 已归档，只读；要改需求请新建一张单")
        return None
    return card


def cmd_progress(root, args):
    card = load_active(root, args.key)
    if card is None:
        return 1
    card.add_progress(args.text.strip())
    if args.next_step:
        card.set_next(args.next_step.strip())
    card.save()
    print(f"已记进度：任务单-{card.key}")
    return 0


def cmd_evidence(root, args):
    card = load_active(root, args.key)
    if card is None:
        return 1
    if not card.mark_evidence(args.index, args.evidence.strip()):
        print(f"没有第 {args.index} 条验收项，先看 ledger.py resume {card.key}")
        return 1
    card.save()
    pending = [i for i, item in enumerate(card.acceptance(), 1) if not (item["checked"] and item["evidence"])]
    print(f"已填证据：任务单-{card.key} 第 {args.index} 条")
    if pending:
        print(f"还有 {len(pending)} 条验收待补证据")
    else:
        print(f"验收项齐了，核对后运行 ledger.py finish {card.key}")
    return 0


def cmd_finish(root, cfg, args):
    """按目标顺序填实测证据，整单自查通过才写入一次。"""
    from check import check_candidate

    card = load_active(root, args.key)
    if card is None:
        return 1
    if card.status != "开发中":
        print(f"当前为{card.status}，只对开发中的任务收尾")
        return 1
    if args.proofs and len(args.proofs) != len(card.acceptance()):
        print(f"需按顺序给 {len(card.acceptance())} 条证据，或不带参数沿用已填证据")
        return 1
    for index, proof in enumerate(args.proofs, 1):
        card.mark_evidence(index, " ".join(proof.splitlines()).strip())
    try:
        bound = delivery.prepare(root, cfg, card)
    except (ValueError, OSError) as exc:
        print(exc)
        return 1
    needs_review = card.meta.get("风险") in ("中", "高")
    try:
        version = review_version(root, cfg, allow_unprotected_staged=not needs_review)
    except ValueError as exc:
        print(exc)
        return 1
    if version and not needs_review:
        print("涉及受保护路径，请核对任务和改动范围，按后果定为中或高风险后送审")
        return 1
    if version:
        card.set_meta("送审版本", version)
    card.set_meta("复审", "")
    card.set_meta("状态", "待审核" if needs_review else "待验收")
    card.set_next("独立复审，核对本次差异和验收证据" if needs_review else "等负责人验收")
    card.add_progress(f"已自查，{len(card.acceptance())} 项实测证据见目标栏，转{card.status}")
    issues = card_problems(card, require_evidence=True)
    if issues:
        print("未收尾：" + "；".join(issues))
        return 1
    original = card.path.read_bytes()
    receipt = {}
    result = check_candidate(root, cfg, card, receipt=receipt)
    if result:
        return 1
    try:
        delivery.clean_scope(root, card)
        if delivery.snapshot(root) != bound:
            raise ValueError("测试期间暂存版本发生变化，停止交付并重新测试。")
    except (ValueError, OSError) as exc:
        print(exc)
        return 1
    try:
        delivery.record(card, bound, receipt)
    except ValueError as exc:
        print(exc)
        return 1
    if card.path.read_bytes() != original:
        print("自查期间任务单已变化，未覆盖，请重新 resume 核对")
        return 1
    card.save()
    print(f"{card.key} {card.status}，{card.next_step()}")
    return 0


def cmd_set(root, args):
    card = load_active(root, args.key)
    if card is None:
        return 1
    old_status = card.status
    if args.status in ("待审核", "待验收") and args.status != old_status:
        print("V8 禁止手动跳过技术门禁；使用 finish 或独立 review 推进状态。")
        return 1
    if args.status == old_status:
        print(f"任务单-{card.key} 已是：{old_status}")
        return 0
    if args.status == "开发中":
        delivery.clear_receipt(card)
    card.set_meta("状态", args.status)
    issues = card_problems(card)
    if issues:
        print("不能转状态：" + "；".join(issues))
        return 1
    note = f"状态 {old_status or '未填'} 改为 {args.status}"
    card.add_progress(note)
    card.save()
    print(f"任务单-{card.key} 现在是：{args.status}")
    return 0


def cmd_review(root, args):
    card = load_active(root, args.key)
    if card is None:
        return 1
    if card.status != "待审核":
        print(f"当前状态是“{card.status or '空'}”，须在待审核状态下记复审（先运行 ledger.py finish {card.key} 完成测试并送审）")
        return 1
    note = args.note.strip()
    if not note:
        print("复审结论不能为空，写清谁复审的、结论和版本")
        return 1
    try:
        delivery.clean_scope(root, card)
        delivery.verify(root, load_config(root), card)
        if not " ".join((args.reviewer or "").split()) or " ".join(args.reviewer.split()) == card.meta.get("开发会话"):
            raise ValueError("复审必须由未参与开发的独立会话登记 --reviewer。")
        if args.version != card.meta.get("验收指纹"):
            raise ValueError("复审须提供当前送审索引中的 --version 验收指纹。")
    except (ValueError, OSError) as exc:
        print(exc)
        return 1
    if args.reject:
        delivery.clear_receipt(card)
        card.set_meta("状态", "开发中")
        card.set_meta("复审", f"退回：{note}")
        card.meta.pop("送审版本", None)
        card.set_next("修复复审问题后重新送审")
        card.add_progress(f"独立复审退回：{note}")
        card.save()
        print(f"已退回重改：任务单-{card.key} 回到开发中，改完重新 finish {card.key}")
        return 0
    try:
        version = review_version(root, load_config(root))
    except ValueError as exc:
        print(exc)
        return 1
    if version != card.meta.get("送审版本", ""):
        print("受保护文件与送审版本不一致，转开发中后重新 finish 并复审")
        return 1
    card.set_meta("复审", f"通过：{note}")
    card.add_progress(f"独立复审通过：{note}")
    card.set_meta("复审会话", " ".join(args.reviewer.split()))
    card.set_meta("复审指纹", args.version)
    card.set_meta("状态", "待验收")
    card.set_next("等负责人体验验收")
    card.save()
    print(f"已记复审：任务单-{card.key}，已转待验收")
    return 0


def cmd_risk(root, args):
    card = load_active(root, args.key)
    if card is None:
        return 1
    old = card.meta.get("风险", "未填")
    if delivery.LEVEL[args.level] < delivery.LEVEL.get(old, 0):
        print("V8 已登记的风险不能自动降低；错误定级需暂停，由负责人确认后重建任务。")
        return 1
    if card.status != "开发中":
        print("先转开发中重新验证，再调整风险。")
        return 1
    card.set_meta("风险", args.level)
    card.add_progress(f"风险等级 {old} 改为 {args.level}")
    card.save()
    print(f"任务单-{card.key} 风险等级：{args.level}")
    return 0


def cmd_archive(root, args):
    card = load_active(root, args.key)
    if card is None:
        return 1
    if card.status != "待验收":
        print(f"当前状态是“{card.status or '空'}”，负责人确认验收（待验收）后才能归档")
        return 1
    try:
        delivery.clean_scope(root, card)
        delivery.verify(root, load_config(root), card, reviewed=True)
        if args.owner_confirm != f"确认验收 {card.key}":
            raise ValueError("须先收到负责人实际体验后的明确回复：确认验收 " + card.key)
        if delivery.material(delivery.index_changes(root)):
            raise ValueError("先完成本次经门禁检查的本地提交，再归档；推送、上线另行授权。")
    except (ValueError, OSError) as exc:
        print(exc)
        return 1
    issues = card_problems(card)
    if issues:
        print("不能归档：" + "；".join(issues))
        return 1
    archive_dir = root / ARCHIVE_DIR
    archive_dir.mkdir(parents=True, exist_ok=True)
    target = archive_dir / card.path.name
    if target.exists():
        print(f"归档目录已有同名文件：{target.name}，先核对再归档")
        return 1
    card.set_meta("状态", "已归档")
    card.add_progress("负责人验收通过，归档")
    card.save()
    card.path.replace(target)
    print(f"已归档：{rel(root, target)}")
    return 0


def cmd_resume(root, args):
    card = find_card(root, args.key)
    if card is None:
        print(f"找不到任务单：{args.key}")
        return 1
    lines = [f"任务单 {card.key}｜{card.status}｜{card.title}", "目标与验收："]
    items = card.acceptance()
    if not items:
        lines.append("  （未登记）")
    for pos, item in enumerate(items, 1):
        mark = "x" if item["checked"] else " "
        evidence = f"　证据：{item['evidence']}" if item["evidence"] else ""
        lines.append(f"  {pos}. [{mark}] {item['text']}{evidence}")
    limits = [line.strip()[2:].strip() for line in card.sections.get("范围和限制", [])
              if line.strip().startswith("- ")]
    lines.append("范围和限制：" + ("；".join(limits) if limits else "未填"))
    progress = [line.strip() for line in card.sections.get("进度和证据", []) if line.strip()]
    lines.append(f"进度和证据（共 {len(progress)} 条，看最近 3 条）：")
    lines += [f"  {line}" for line in progress[-3:]]
    lines.append("下一步：" + (card.next_step() or "未填"))
    risk = card.meta.get("风险", "低")
    review = card.meta.get("复审", "").strip()
    lines.append(f"风险：{risk}｜复审：{review or ('未复审' if risk in ('中', '高') else '不需')}")
    lines.append("文件：" + card.path.relative_to(root).as_posix())
    lines.append("旧记录不替代现行授权；接手前先核对工作区实际改动和上次证据。")
    print("\n".join(lines))
    return 0


def cmd_handoff(root, args, cfg):
    path = write_handoff(root, cfg, args.topic, args.summary, args.next_step)
    print(f"已保存接力现场：{rel(root, path)}")
    return 0


def cmd_pause(root, args, cfg):
    """一句话保存现场：自动把任务单摘要写成交接单。"""
    card = load_active(root, args.key)
    if card is None:
        return 1
    items = card.acceptance()
    done = sum(1 for item in items if item["checked"] and item["evidence"])
    progress = [line.strip()[2:] for line in card.sections.get("进度和证据", [])
                if line.strip().startswith("- ")]
    summary = "\n".join([
        f"任务单 {card.key}｜{card.status}｜风险 {card.meta.get('风险', '低')}",
        f"验收：{done}/{len(items)} 条已带证据",
        "最近进度：" + (progress[-1] if progress else "暂无"),
        "补充：" + (args.note.strip() if args.note else "无"),
        "未测项和遗留以原任务单为准，接手先核对工作区改动。",
    ])
    path = write_handoff(root, cfg, card.title or "现场", summary, card.next_step())
    print(f"已保存接力现场：{rel(root, path)}")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="ledger.py", description="V8.0 任务单与接力")
    sub = parser.add_subparsers(dest="cmd", required=True)
    one = sub.add_parser("pending", help="看底线和未完任务")
    one.add_argument("--brief", action="store_true", help="只列最近三张任务单")
    one = sub.add_parser("finish", help="一次填证据、自查并送审或待验收")
    one.add_argument("key")
    one.add_argument("proofs", nargs="*")
    one = sub.add_parser("new", help="建单")
    one.add_argument("title")
    one.add_argument("--goal", action="append", default=[], help="验收项，可多次传")
    one.add_argument("--developer", help="当前开发会话标识")
    one.add_argument("--risk", default=None, choices=list(RISKS),
                     help="风险等级：AI 按出错后果判断后填入（低/中/高）")
    one = sub.add_parser("risk", help="改风险等级")
    one.add_argument("key")
    one.add_argument("level", choices=list(RISKS))
    one = sub.add_parser("review", help="待审核时记独立复审结论")
    one.add_argument("key")
    one.add_argument("note")
    one.add_argument("--reject", action="store_true", help="复审不通过，退回开发中重改")
    one.add_argument("--reviewer", help="独立审核会话标识")
    one.add_argument("--version", help="V8 送审验收指纹")
    one = sub.add_parser("progress", help="记进度")
    one.add_argument("key")
    one.add_argument("text")
    one.add_argument("--next", dest="next_step")
    one = sub.add_parser("evidence", help="给第 N 条验收填证据并勾选")
    one.add_argument("key")
    one.add_argument("index", type=int)
    one.add_argument("evidence")
    one = sub.add_parser("set", help="改状态")
    one.add_argument("key")
    one.add_argument("status", choices=[s for s in STATUSES if s != "已归档"])
    one = sub.add_parser("archive", help="归档（负责人验收后）")
    one.add_argument("key")
    one.add_argument("--owner-confirm", help="记录负责人亲自回复的确认验收 编号")
    one = sub.add_parser("developer", help="为接续中的任务登记开发会话（仅开发中）")
    one.add_argument("key")
    one.add_argument("session")
    one = sub.add_parser("resume", help="看原单四行摘要，接旧活用")
    one.add_argument("key")
    one = sub.add_parser("handoff", help="保存会话交接")
    one.add_argument("topic")
    one.add_argument("summary")
    one.add_argument("--next", dest="next_step")
    one = sub.add_parser("pause", help="按任务单摘要自动保存接力现场")
    one.add_argument("key")
    one.add_argument("note", nargs="?", default="")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        root = find_root()
        cfg = load_config(root)
    except ProjectNotFound as exc:
        print(exc)
        return 2
    hint = start_hint(root)
    if hint:
        print(hint)
        return 0 if args.cmd == "pending" else 1
    if args.cmd == "pending":
        duplicates = duplicate_problems(card_paths(root))
        if duplicates:
            print(duplicates[0][2])
            return 1
        print(pending_text(root, cfg, args.brief))
        return 0
    if args.cmd == "finish":
        return cmd_finish(root, cfg, args)
    if args.cmd == "new":
        return cmd_new(root, args)
    if args.cmd == "developer":
        card = load_active(root, args.key)
        if card is None or card.status != "开发中" or not args.session.strip():
            print("只可为开发中任务登记开发会话。")
            return 1
        delivery.clear_receipt(card)
        card.set_meta("开发会话", " ".join(args.session.split()))
        card.save()
        return 0
    if args.cmd == "progress":
        return cmd_progress(root, args)
    if args.cmd == "evidence":
        return cmd_evidence(root, args)
    if args.cmd == "set":
        return cmd_set(root, args)
    if args.cmd == "risk":
        return cmd_risk(root, args)
    if args.cmd == "review":
        return cmd_review(root, args)
    if args.cmd == "archive":
        return cmd_archive(root, args)
    if args.cmd == "resume":
        return cmd_resume(root, args)
    if args.cmd == "pause":
        return cmd_pause(root, args, cfg)
    return cmd_handoff(root, args, cfg)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except CardNumberError as exc:
        print(exc)
        sys.exit(1)
