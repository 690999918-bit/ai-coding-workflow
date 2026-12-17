"""已有未安装底座的项目安全接入 V8.1 底座。"""

import json
import shutil
from pathlib import Path
from uuid import uuid4

from common import ProjectNotFound, read_project_card
from scaffold import CACHE_DIRS, SLUG_RE, TEMPLATES, build_adapters, dump_json, sha256
from upgrade_backup import backup_upgrade, validate_upgrade_paths

ENGINE_PREFIXES = (".agents/scripts/", ".agents/hooks/", ".agents/templates/", "规则/")
ENGINE_FILES = {"AGENTS.md", "GEMINI.md", "CLAUDE.md", "VERSION", "使用说明.md"}
LEGACY_NOTES = (
    ("1-中文记忆库/02-公共字段库.md", "旧公共字段库已保留，请核对合并到 1-中文记忆库/05-公共字段库.md"),
    ("1-中文记忆库/04-待办想法池.md", "旧待办想法池已保留，请核对合并到 1-中文记忆库/06-待办想法池.md"),
    ("1-中文记忆库/当前功能板块", "旧功能板块已保留，请把现行规则与禁恢复项整理到 02 和 03"),
    ("1-中文记忆库/历史改动与联动区", "旧归档已保留，后续新归档将写入 1-中文记忆库/历史归档"),
    ("1-中文记忆库/正在干的活/会话交接", "旧交接目录已保留，后续新交接将写入 1-中文记忆库/会话交接"),
    ("规范", "旧规范目录已保留，V8.0 日常按 规则/ 短篇执行，核对无定制后可归档"),
    (".agents/project-guard.json", "已继承其中的快查/保护路径（若有），正则禁词请按需核对填入 project.json"),
)


def _is_engine(rel):
    return rel in ENGINE_FILES or rel.startswith(ENGINE_PREFIXES)


def _validate_target(target, base_dir, args):
    if not SLUG_RE.fullmatch(args.slug or ""):
        raise SystemExit("英文标识要用小写字母、数字和连字符，例如 demo-project")
    if args.template not in TEMPLATES:
        raise SystemExit(f"模板不认识：{args.template}，可选：{'、'.join(TEMPLATES)}")
    if args.template == "framework" and not args.framework.strip():
        raise SystemExit("框架项目须填写 --framework 框架名")
    if not target.is_dir() or target.is_symlink() or target.is_junction():
        raise SystemExit(f"目标目录不存在或包含链接，无法接入：{target}")
    if target.resolve() == base_dir.resolve() or target.name.casefold() in ("v8.1-母版", "v8.0-母版", f"v{7}-母版"):
        raise SystemExit("不能对 V8.1-母版 原件执行接入")
    if not any(target.iterdir()):
        raise SystemExit("目标目录为空，请直接复制 V8.1-母版 或使用 install.py init")
    if (target / ".agents/manifest.json").exists():
        raise SystemExit("目标已有 .agents/manifest.json，已有底座安装记录，请用 status 或 upgrade")


def _find_obsolete_scripts(target, active_set):
    scripts_dir = target / ".agents/scripts"
    if not scripts_dir.is_dir() or scripts_dir.is_symlink() or scripts_dir.is_junction():
        return []
    obsolete = []
    for path in sorted(scripts_dir.rglob("*")):
        if any(p in CACHE_DIRS for p in path.parts):
            continue
        if path.is_symlink() or path.is_junction():
            raise SystemExit(f"脚本目录包含链接，请先核对：{path}")
        if not path.is_file():
            continue
        rel = path.relative_to(target).as_posix()
        if rel not in active_set:
            obsolete.append(rel)
    return obsolete


def _load_legacy_guard(target, card):
    guard_path = target / ".agents/project-guard.json"
    if not guard_path.is_file():
        return
    try:
        guard = json.loads(guard_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"无法读取旧配置 .agents/project-guard.json：{exc}") from exc
    if not isinstance(guard, dict):
        return
    if not card.get("check_cmd") and isinstance(guard.get("check_cmd"), str):
        card["check_cmd"] = guard["check_cmd"].strip()
    if not card.get("protected_paths") and isinstance(guard.get("guard_files"), list):
        kept = [p.strip() for p in guard["guard_files"]
                if isinstance(p, str) and p.strip() and not p.strip().startswith(".agents/")]
        card["protected_paths"] = kept


def _build_card(base_dir, target, version, args, card_rel):
    card = json.loads((base_dir / card_rel).read_text(encoding="utf-8"))
    card.update({
        "version": version,
        "project_id": uuid4().hex,
        "name": (args.name or "").strip() or target.name,
        "slug": args.slug,
        "code_template": "" if args.template == "none" else args.template,
        "code_layout": args.layout,
        "framework": args.framework.strip(),
    })
    if (target / card_rel).exists():
        try:
            existing = read_project_card(target)
        except ProjectNotFound as exc:
            raise SystemExit(f"目标已有损坏的 {card_rel}，未覆盖：{exc}") from exc
        for key in ("project_id", "banned_words", "protected_paths", "grandfathered",
                    "baseline_initialized", "check_cmd", "limits"):
            if existing.get(key):
                card[key] = existing[key]
    _load_legacy_guard(target, card)
    return card


def _plan_adopt(target, base_dir, files, adapters, active):
    plan = {"update": [], "add": [], "preserve": [], "same": [],
            "remove": _find_obsolete_scripts(target, active), "adapters": list(adapters)}
    for rel in files:
        src, dst = base_dir / rel, target / rel
        if not dst.exists():
            plan["add"].append(rel)
        elif sha256(dst) == sha256(src):
            plan["same"].append(rel)
        elif _is_engine(rel):
            plan["update"].append(rel)
        else:
            plan["preserve"].append(rel)
    validate_upgrade_paths(target, active, plan["remove"])
    return plan


def _print_plan(target, version, plan):
    groups = (("update", "更新底座脚本与规则"), ("add", "补齐缺失底座文件"),
              ("preserve", "保留已有项目记忆与配置"), ("remove", "备份并清理旧版淘汰脚本"))
    print(f"接入目标：{target} -> {version}")
    for key, title in groups:
        if plan[key]:
            print(f"{title}（{len(plan[key])} 个）：")
            for rel in plan[key]:
                print(f"  {rel}")
    notes = [msg for rel, msg in LEGACY_NOTES if (target / rel).exists()]
    if notes:
        print("发现旧版资料（均已原样保留，请按需核对）：")
        for msg in notes:
            print(f"  - {msg}")


def run_adopt(args, base_dir, files, version, manifest_rel, card_rel):
    target = Path(args.target).resolve()
    _validate_target(target, base_dir, args)
    adapters = build_adapters()
    active = {*files, manifest_rel, card_rel, *adapters}
    card = _build_card(base_dir, target, version, args, card_rel)
    plan = _plan_adopt(target, base_dir, files, adapters, active)
    _print_plan(target, version, plan)
    if args.dry_run:
        print("[预演] 未写入任何文件")
        return 0
    try:
        backup = backup_upgrade(target, plan, manifest_rel, card_rel)
    except OSError as exc:
        raise SystemExit(f"接入前备份失败，项目未改动：{exc}") from exc
    print(f"接入前备份：{backup}")
    for rel in plan["update"] + plan["add"]:
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(base_dir / rel, dst)
    for rel in plan["remove"]:
        (target / rel).unlink(missing_ok=True)
    dump_json(target / card_rel, card)
    for rel, content in adapters.items():
        dump_json(target / rel, content)
    # 保留的记忆与配置文件登记母版指纹，后续升级自动识别为项目定制不覆盖。
    managed = {rel: sha256(base_dir / rel) for rel in files}
    for rel in (card_rel, *adapters):
        managed[rel] = sha256(target / rel)
    dump_json(target / manifest_rel, {"version": version, "files": managed})
    print(f"已接入 {version}（未改动 2-代码区 与已有记忆文件）")
    print("接下来：1) Git 项目运行 git config --local core.hooksPath .agents/hooks；"
          "2) 老代码超标运行 check.py --baseline；3) 核对 .agents/project.json 后运行 check.py")
    return 0
