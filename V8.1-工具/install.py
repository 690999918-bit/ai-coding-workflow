"""V8.1 底座安装与升级。

用法：
  python -B -X utf8 V8.1-工具/install.py init <目标目录> --name 中文名 --slug english-id [--dry-run]
  python -B -X utf8 V8.1-工具/install.py adopt <已有项目目录> --slug english-id --template 类型 [--dry-run]
  python -B -X utf8 V8.1-工具/install.py upgrade <项目目录> [--dry-run]
  python -B -X utf8 V8.1-工具/install.py status <项目目录>

规则：项目里没改过的底座文件才升级覆盖；项目改过的保留并列出；新增文件按需补上。
"""

import argparse
import json
import shutil
import sys
from pathlib import Path
from uuid import uuid4

BASE = Path(__file__).resolve().parent.parent / "V8.1-母版"
sys.path.insert(0, str(BASE / ".agents/scripts"))
from common import ProjectNotFound, read_project_card
from scaffold import (CACHE_DIRS, SLUG_RE, TEMPLATES, _probe_python as _probe_python, build_adapters,
                      dump_json, materialize_template, resolve_hook_python as resolve_hook_python,
                      sha256)
from adopt import run_adopt
from upgrade_backup import backup_upgrade, validate_upgrade_paths
from upgrade_transaction import JOURNAL, atomic_write, json_bytes, pending, recover, start

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "V8.1-模板"
PROJECT_CARD = ".agents/project.json"
MANIFEST = ".agents/manifest.json"
SKIP = {MANIFEST, PROJECT_CARD, ".agents/hooks.json", ".codex/hooks.json", ".claude/settings.json",
        ".agents/check-cache.json", ".agents/bootstrap.lock"}


def base_version():
    return (BASE / "VERSION").read_text(encoding="utf-8").strip()


def base_files(include_templates=False):
    files = []
    for path in sorted(BASE.rglob("*")):
        if not path.is_file() or any(p in CACHE_DIRS for p in path.parts):
            continue
        rel = path.relative_to(BASE).as_posix()
        if rel in SKIP or (not include_templates and rel.startswith(".agents/templates/")):
            continue
        files.append(rel)
    return files


def _prune_empty_template_dirs(project, rel):
    if not rel.startswith(".agents/templates/"):
        return
    folder = (project / rel).parent
    limit = (project / ".agents").resolve()
    while folder.resolve() != limit and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        folder = folder.parent


def cmd_init(args):
    target = Path(args.target).resolve()
    if not SLUG_RE.match(args.slug):
        print("英文标识要用小写字母、数字和连字符，例如 demo-project")
        return 1
    if args.template not in TEMPLATES:
        print(f"模板不认识：{args.template}，可选：{'、'.join(TEMPLATES)}")
        return 1
    if target.exists() and any(target.iterdir()):
        print(f"目标目录已有内容，不覆盖：{target}")
        return 1
    version = base_version()
    files = base_files()
    if args.dry_run:
        print(f"[预演] 将安装 {version} 到 {target}，共 {len(files) + 4} 个文件，模板 {args.template}")
        return 0
    target.mkdir(parents=True, exist_ok=True)
    for rel in files:
        src = BASE / rel
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    card = json.loads((BASE / PROJECT_CARD).read_text(encoding="utf-8"))
    card.update({"version": version, "project_id": uuid4().hex, "name": args.name, "slug": args.slug,
                 "code_template": "" if args.template == "none" else args.template,
                 "code_layout": args.layout,
                 "framework": args.framework.strip()})
    dump_json(target / PROJECT_CARD, card)
    adapters = build_adapters()
    for rel, content in adapters.items():
        dump_json(target / rel, content)
    managed = {rel: sha256(target / rel) for rel in [*files, PROJECT_CARD, *adapters]}
    dump_json(target / MANIFEST, {"version": version, "files": managed})
    print(f"已安装 {version}：{target}（{len(managed)} 个文件）")
    if args.template not in ("none", "framework"):
        print(materialize_template(target, args.slug, args.template, args.layout))
        print(f"模板说明：{TEMPLATES_DIR / args.template / '模板说明.md'}")
        if args.template == "web-fullstack":
            layout_name = "按层（api/services/storage/channels）" if args.layout == "layer" else "按功能模块（modules/<模块>/）"
            print(f"后端布局：{layout_name}")
    elif args.template == "framework":
        name = args.framework.strip() or "所用框架"
        print(f"框架项目：按 {name} 官方目录放文件，不套固定分层骨架，也不强加 web/views/ 等目录")
        print("把框架名和实际目录分层写进 1-中文记忆库/00-项目总览与代码地图.md")
    else:
        print("未选代码区模板：2-代码区 按通用规则自行分层（可用 --template 选择模板或 --template framework）")
    print("接下来：")
    print("1. 填 1-中文记忆库/00-项目总览与代码地图.md 和 .agents/project.json")
    print("   check_cmd 为空，未运行项目测试。protected_paths 为空，未登记项目关键路径，仍按底座强制风险规则执行。")
    print("2. 正式交付必须使用 Git：由开发 AI 初始化仓库并启用 .agents/hooks；负责人无需运行命令。")
    print('3. 开工：python -B -X utf8 .agents/scripts/ledger.py pending')
    return 0


def _plan_adapters(project, managed, adapters, plan):
    for rel, content in adapters.items():
        dst = project / rel
        old_hash = managed.get(rel)
        if dst.exists() and old_hash and sha256(dst) != old_hash:
            plan["keep"].append(rel)
            continue
        try:
            current = json.loads(dst.read_text(encoding="utf-8")) if dst.exists() else None
        except (OSError, ValueError):
            current = None
        if current != content:
            plan["adapters"].append(rel)


def _plan_obsolete(project, managed, active_set, plan):
    for rel, old_hash in list(managed.items()):
        if rel in active_set:
            continue
        dst = project / rel
        if not dst.exists():
            plan["gone"].append(rel)
        elif sha256(dst) == old_hash:
            plan["remove"].append(rel)
        else:
            plan["keep_obsolete"].append(rel)


def plan_upgrade(project):
    validate_upgrade_paths(project, [MANIFEST, PROJECT_CARD])
    manifest_path = project / MANIFEST
    if not manifest_path.is_file():
        raise SystemExit(f"找不到安装记录 {MANIFEST}，请确认这是已安装底座的项目并从备份恢复")
    try:
        card = read_project_card(project)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ProjectNotFound as exc:
        raise SystemExit(str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise SystemExit(f"无法读取 {MANIFEST}，请从备份恢复：{exc}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict) or not manifest["files"]:
        raise SystemExit(f"安装记录 {MANIFEST} 缺少文件清单，请从备份恢复")
    if manifest.get("seed") or manifest.get("initializing"):
        raise SystemExit("母版或副本初始化尚未完成，不能升级。请在新项目中先完成初始化")
    managed = manifest["files"]
    if card.get("version") != base_version():
        print(f"项目小卡版本 {card.get('version', '未填')}，升级时同步为 {base_version()}")
    adapters = build_adapters()
    files = base_files()
    active = {*files, PROJECT_CARD, *adapters}
    validate_upgrade_paths(project, active, managed)
    plan = {"update": [], "add": [], "keep": [], "conflict": [], "same": [],
            "adapters": [], "remove": [], "gone": [], "keep_obsolete": []}
    for rel in files:
        src, dst = BASE / rel, project / rel
        new_hash = sha256(src)
        old_hash = managed.get(rel)
        if old_hash is None:
            (plan["conflict"] if dst.exists() else plan["add"]).append(rel)
        elif not dst.exists():
            plan["add"].append(rel)
        elif sha256(dst) == old_hash:
            (plan["same"] if old_hash == new_hash else plan["update"]).append(rel)
        else:
            plan["keep"].append(rel)
    _plan_adapters(project, managed, adapters, plan)
    _plan_obsolete(project, managed, active, plan)
    return manifest, plan, adapters, card


def cmd_upgrade(args):
    project = Path(args.project).resolve()
    pending(project)
    manifest, plan, adapters, card = plan_upgrade(project)
    old_version = manifest.get("version", "?")
    new_version = base_version()
    labels = (("update", "升级"), ("add", "补上新增或丢失"), ("remove", "清理已淘汰旧底座文件"),
              ("keep", "项目改过，保留不动"), ("keep_obsolete", "底稿已淘汰但项目改过，保留不动"),
              ("conflict", "新文件与项目同名，未覆盖"))
    for label, title in labels:
        if plan[label]:
            print(f"{title}（{len(plan[label])} 个）：")
            for rel in plan[label]:
                print(f"  {rel}")
    if plan["adapters"]:
        print(f"同步钩子配置（{len(plan['adapters'])} 个）：")
        for rel in plan["adapters"]:
            print(f"  {rel}")
    has_writes = any(plan[k] for k in ("update", "add", "adapters", "remove", "gone"))
    if not has_writes and old_version == new_version and card.get("version") == new_version:
        print(f"没有需要写入的更新（项目 {old_version}，底稿 {new_version}）")
        return 0
    if args.dry_run:
        print(f"[预演] 将从 {old_version} 升到 {new_version}，未写入任何文件")
        return 0
    try:
        backup = backup_upgrade(project, plan, MANIFEST, PROJECT_CARD)
    except OSError as exc:
        raise SystemExit(f"升级前备份失败，项目未改动：{exc}") from exc
    print(f"升级前备份：{backup}")
    paths = [MANIFEST, PROJECT_CARD, *plan["update"], *plan["add"], *plan["remove"], *plan["adapters"]]
    try:
        start(project, backup, paths)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"无法建立升级事务，未开始写入：{exc}") from exc
    try:
        managed = manifest["files"]
        for rel in plan["update"] + plan["add"]:
            src, dst = BASE / rel, project / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(dst, src.read_bytes(), src.stat().st_mode & 0o777)
            managed[rel] = sha256(src)
        for rel in plan["remove"]:
            (project / rel).unlink(missing_ok=True)
            _prune_empty_template_dirs(project, rel)
            managed.pop(rel, None)
        for rel in plan["gone"]:
            managed.pop(rel, None)
        for rel in plan["adapters"]:
            atomic_write(project / rel, json_bytes(adapters[rel]))
            managed[rel] = sha256(project / rel)
        card_path = project / PROJECT_CARD
        if card.get("version") != new_version:
            untouched = sha256(card_path) == managed.get(PROJECT_CARD)
            card["version"] = new_version
            atomic_write(card_path, json_bytes(card))
            if untouched:
                managed[PROJECT_CARD] = sha256(card_path)
        manifest["version"] = new_version
        atomic_write(project / MANIFEST, json_bytes(manifest))
        for rel in plan["update"] + plan["add"] + plan["adapters"]:
            if sha256(project / rel) != managed[rel]:
                raise OSError(f"升级指纹核验失败：{rel}")
        if any((project / rel).exists() for rel in plan["remove"]):
            raise OSError("旧文件清理核验失败")
        if read_project_card(project).get("version") != new_version or json.loads((project / MANIFEST).read_text("utf8")) != manifest:
            raise OSError("升级版本核验失败")
        (project / JOURNAL).unlink()
    except BaseException as exc:
        try:
            recover(project, {*base_files(), MANIFEST, PROJECT_CARD, *adapters})
        except (Exception, SystemExit) as rollback_exc:
            raise SystemExit(f"升级失败且自动回滚未完成：{exc}；{rollback_exc}。保留事务与备份，请运行 recover。") from rollback_exc
        raise SystemExit(f"升级失败，已自动回滚并核验原文件：{exc}") from exc
    print(f"已升级：{old_version} -> {new_version}")
    if plan["keep"] or plan["conflict"] or plan["keep_obsolete"]:
        print("以上保留的文件如有需要，请对照底稿手工合并")
    return 0


def cmd_status(args):
    project = Path(args.project).resolve()
    pending(project)
    manifest, plan, _, _ = plan_upgrade(project)
    print(f"项目版本 {manifest.get('version', '?')}，底稿版本 {base_version()}")
    print(f"底座文件 {len(base_files())} 个：未改 {len(plan['same']) + len(plan['update'])}，"
          f"项目改过 {len(plan['keep'])}，可补 {len(plan['add']) + len(plan['update'])}，"
          f"待清旧文件 {len(plan['remove'])}，同名冲突 {len(plan['conflict'])}")
    for rel in plan["keep"]:
        print(f"  项目改过：{rel}")
    for rel in plan["add"] + plan["update"] + plan["adapters"]:
        print(f"  新底稿可用：{rel}")
    for rel in plan["remove"]:
        print(f"  可清理旧文件：{rel}")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="install.py", description="V8.1 底座安装与升级")
    sub = parser.add_subparsers(dest="cmd", required=True)
    one = sub.add_parser("init", help="安装到新项目")
    one.add_argument("target")
    one.add_argument("--name", required=True)
    one.add_argument("--slug", required=True)
    one.add_argument("--template", required=True, choices=list(TEMPLATES),
                     help="代码区模板：web-static 纯网页 / web-fullstack 前后端分开 / python-tool Python 工具 / none 自定义")
    one.add_argument("--layout", default="module", choices=["module", "layer"],
                     help="前后端模板后端布局：module 按功能模块（默认），layer 按层 api/services/storage/channels")
    one.add_argument("--framework", default="", help="用了什么框架和版本，如 ThinkPHP 5、Vue 3、FastAPI")
    one.add_argument("--dry-run", action="store_true")
    one = sub.add_parser("adopt", help="将尚无底座安装记录的项目安全接入 V8.1")
    one.add_argument("target")
    one.add_argument("--name", default="", help="项目中文名（默认取目录名）")
    one.add_argument("--slug", required=True)
    one.add_argument("--template", required=True, choices=list(TEMPLATES),
                     help="代码区模板：web-static / web-fullstack / python-tool / framework / none")
    one.add_argument("--layout", default="module", choices=["module", "layer"])
    one.add_argument("--framework", default="", help="所用框架和版本，如 ThinkPHP 5、Vue 3、FastAPI")
    one.add_argument("--dry-run", action="store_true")
    one = sub.add_parser("upgrade", help="升级项目内的底座文件")
    one.add_argument("project")
    one.add_argument("--dry-run", action="store_true")
    one = sub.add_parser("recover", help="恢复中断的升级事务（先停止其他进程及编辑）")
    one.add_argument("project")
    one = sub.add_parser("status", help="看项目与底稿差多少")
    one.add_argument("project")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.cmd == "init":
        return cmd_init(args)
    if args.cmd == "adopt":
        return run_adopt(args, BASE, base_files(), base_version(), MANIFEST, PROJECT_CARD)
    if args.cmd == "upgrade":
        return cmd_upgrade(args)
    if args.cmd == "recover":
        try:
            archive = recover(Path(args.project).resolve(), {*base_files(), MANIFEST, PROJECT_CARD, *build_adapters()})
        except (OSError, ValueError, KeyError) as exc:
            raise SystemExit(f"恢复失败，保留事务和备份：{exc}") from exc
        print(f"恢复完成：{archive}")
        return 0
    return cmd_status(args)


if __name__ == "__main__":
    sys.exit(main())
