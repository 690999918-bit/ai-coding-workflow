"""从独立母版副本首次开工。初始化记录先落盘，自检通过后才转为正式安装记录。"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from common import MARKER, MEMORY, ProjectNotFound, git_bin, read_project_card, start_hint
from scaffold import CACHE_DIRS, SLUG_RE, TEMPLATES, build_adapters, sha256, template_files

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ".agents/manifest.json"
MAP = f"{MEMORY}/00-项目总览与代码地图.md"
LOCK = ".agents/bootstrap.lock"
ADAPTERS = (".agents/hooks.json", ".codex/hooks.json", ".claude/settings.json")


def encoded(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf8")


def write_file(path, data, original):
    """仅替换底稿原件。新业务文件独占落盘，不能覆盖并行写入。"""
    if path.is_file() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / ".agents", prefix=".v8-start-") as folder:
        temp = Path(folder) / "data"
        temp.write_bytes(data)
        if original is None:
            os.link(temp, path)
            return
        if sha256(path) != original:
            raise ValueError(f"{path.name} 已变化，请核对后继续。")
        os.replace(temp, path)


def acquire(handle):
    """系统在进程退出时释放锁，保留空锁文件防止并发创建两个锁。"""
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise ValueError("另一会话正在初始化，请等完成后重新核对。") from exc
    except PermissionError as exc:
        raise ValueError("初始化锁正在使用或目录不可写，请先核对。") from exc


def git(*args):
    result = subprocess.run([git_bin(), *args], cwd=ROOT, capture_output=True, timeout=30,
                            encoding="utf8", errors="replace", check=False)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"Git 命令未成功：{args[0]}")
    return result.stdout.strip()


def check_location(resuming):
    if ROOT != Path.cwd().resolve():
        raise ValueError("请在当前副本的根目录运行，避免改错项目。")
    if any(os.environ.get(k) for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")):
        raise ValueError("当前环境指定了其他 Git 工作区，请核对目录后再开工。")
    if any((p / ".git").exists() or (p / ".agents/manifest.json").is_file() for p in ROOT.parents):
        raise ValueError("上级目录已有 Git 仓库，请核对项目归属。")
    repo = ROOT / ".git"
    if repo.exists() and (not resuming or not repo.is_dir() or repo.resolve() != repo):
        raise ValueError("已有 Git 仓库，请确认是不是已有项目，未重新初始化。")
    git("--version")


def check_copy(files, outputs):
    """识别不完整复制、既有业务数据和初始化中断后的人工编辑。"""
    allowed = set(files) | set(outputs) | {LOCK, MANIFEST, ".agents/check-cache.json"}
    for current, dirs, names in os.walk(ROOT):
        folder = Path(current)
        for name in [*dirs, *names]:
            path = folder / name
            if path.is_symlink() or path.resolve() != path:
                raise ValueError(f"发现链接，请先核对：{path}")
        dirs[:] = [d for d in dirs if d not in (".git", *CACHE_DIRS)]
        if folder == ROOT / ".agents":
            dirs[:] = [d for d in dirs if not d.startswith((".v8-start-", f".v{7}-start-"))]
        for name in names:
            rel = (folder / name).relative_to(ROOT).as_posix()
            if rel not in allowed and name not in (".DS_Store", "desktop.ini", "Thumbs.db"):
                raise ValueError(f"发现已有文件 {rel}，请先核对来源，不覆盖。")
    for rel in set(files) | set(outputs):
        path = ROOT / rel
        if rel in outputs and path.is_file() and path.read_bytes() == outputs[rel]:
            continue
        if rel in files and path.is_file() and sha256(path) == files[rel]:
            continue
        if rel not in files and not path.exists():
            continue
        raise ValueError(f"{rel} 已改动或丢失，保留现场，请核对后再继续。")


def project_plan(args):
    if not args.slug or not SLUG_RE.fullmatch(args.slug) or not args.template:
        raise ValueError("AI 请按 AGENTS.md 根据开发需求给出 --slug 和 --template，附 --goal 简述用途。")
    if args.template == "framework" and not args.framework.strip():
        raise ValueError("框架项目须填写 --framework 框架名。")
    card = read_project_card(ROOT)
    if card.get("project_id") or card["slug"] != "unnamed" or card["name"] != "待填项目名":
        raise ValueError("已有项目信息，不能作为空白母版重新初始化。")
    card.update(name=ROOT.name, slug=args.slug, project_id=uuid4().hex,
                code_template="" if args.template == "none" else args.template,
                framework=args.framework.strip(), code_layout=args.layout)
    goal = " ".join(args.goal.split()) or "待填（一两句话）"
    layout = card["framework"] or TEMPLATES[args.template]
    overview = (ROOT / MAP).read_text("utf8")
    overview = overview.replace("中文名：待填", "中文名：" + ROOT.name)
    overview = overview.replace("英文标识：待填", "英文标识：" + args.slug)
    overview = overview.replace("做什么：待填（一两句话）", "做什么：" + goal)
    overview = overview.replace("待填（工程名与分层）", f"{args.slug}，{layout}")
    return {"card": card, "map": overview, "adapters": build_adapters()}


def planned_files(plan):
    card = plan["card"]
    if not SLUG_RE.fullmatch(card["slug"]) or card["check_cmd"] or not card["project_id"]:
        raise ValueError("初始化记录异常，请核对原项目。")
    files = template_files(card["slug"], card["code_template"], card["code_layout"])
    files[MARKER.as_posix()] = encoded(card)
    files[MAP] = plan["map"].encode("utf8")
    for rel in ADAPTERS:
        files[rel] = encoded(plan["adapters"][rel])
    return files


def setup_git():
    if not (ROOT / ".git/HEAD").is_file():
        git("init", "-q")
    if Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT:
        raise ValueError("Git 根目录与当前项目不一致。")
    if git("ls-files") or git("for-each-ref", "--count=1"):
        raise ValueError("已有暂存记录或分支，请先核对原项目。")
    current = git("config", "--local", "--list")
    if any(s.lower().startswith("core.hookspath=") and s.split("=", 1)[1] != ".agents/hooks"
           for s in current.splitlines()):
        raise ValueError("已有自定义 Git 钩子，请先核对，未覆盖。")
    for name in ("pre-commit", "commit-msg"):
        hook = ROOT / ".agents/hooks" / name
        if os.name != "nt":
            hook.chmod(hook.stat().st_mode | 0o111)
    git("config", "--local", "core.hooksPath", ".agents/hooks")


def verify():
    if git("config", "--get", "core.hooksPath") != ".agents/hooks":
        raise ValueError("本地提交检查未启用。")
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", ".agents/scripts/check.py"],
                            cwd=ROOT, timeout=90, check=False)
    if result.returncode:
        raise ValueError("初始化自检未通过，已保留现场，核对后无参数重跑 bootstrap.py。")
    git("hook", "run", "pre-commit")


def initialize(args, manifest, fingerprint):
    plan = manifest.get("initializing")
    check_location(bool(plan))
    if not plan:
        check_copy(manifest["files"], {})
        plan = project_plan(args)
        manifest["initializing"] = plan
        write_file(ROOT / MANIFEST, encoded(manifest), fingerprint)
        fingerprint = sha256(ROOT / MANIFEST)
    outputs = planned_files(plan)
    check_copy(manifest["files"], outputs)
    setup_git()
    for rel, content in outputs.items():
        if rel.startswith("2-代码区/") and rel in manifest["files"]:
            raise ValueError(f"底稿混入业务文件，未覆盖：{rel}")
        write_file(ROOT / rel, content, manifest["files"].get(rel))
    verify()
    check_copy(manifest["files"], outputs)
    managed = {rel: digest for rel, digest in manifest["files"].items()
               if not rel.startswith(".agents/templates/")}
    for rel in (MARKER.as_posix(), *ADAPTERS):
        managed[rel] = sha256(ROOT / rel)
    # 地图保留母版指纹，后续升级须识别为项目定制；初始化完成后清理不再需要的母版骨架副本。
    write_file(ROOT / MANIFEST, encoded({"version": manifest["version"], "files": managed}), fingerprint)
    shutil.rmtree(ROOT / ".agents/templates", ignore_errors=True)
    print(f"初始化完成：{plan['card']['name']}，本地 Git 提交检查已实测。可以按需求建单。")


def start(args):
    path = ROOT / MANIFEST
    manifest = json.loads(path.read_text("utf8"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict) or not manifest["files"]:
        raise ValueError("安装记录异常，请先恢复 .agents/manifest.json。")
    if not manifest.get("seed"):
        card = read_project_card(ROOT)
        print(f"已有项目 {card['name']}（{card['slug']}），保留项目身份和原进度。")
        if args.slug and args.slug != card["slug"]:
            raise ValueError("本次英文标识与现有项目不符，请确认是接续还是另建项目。")
        return
    if ROOT.name.casefold() in ("v8.1-母版", "v8.0-母版", f"v{7}-母版"):
        raise ValueError(start_hint(ROOT))
    if not (ROOT / MARKER).is_file() or not (ROOT / MAP).is_file():
        raise ValueError("副本缺少项目小卡或项目地图，请核对来源。")
    if (ROOT / LOCK).is_symlink() or (ROOT / ".agents").resolve() != ROOT / ".agents":
        raise ValueError("初始化目录异常，请核对副本。")
    with (ROOT / LOCK).open("a+b") as handle:
        acquire(handle)
        fingerprint = sha256(path)
        current = json.loads(path.read_text("utf8"))
        if not current.get("seed"):
            raise ValueError("另一会话已初始化，请核对现有项目信息。")
        initialize(args, current, fingerprint)


def main(argv=None):
    parser = argparse.ArgumentParser(description="仅在新副本首次开发时由 AI 初始化")
    parser.add_argument("--slug")
    parser.add_argument("--goal", default="")
    parser.add_argument("--template", choices=list(TEMPLATES))
    parser.add_argument("--framework", default="")
    parser.add_argument("--layout", choices=("module", "layer"), default="module")
    try:
        start(parser.parse_args(argv))
    except (ProjectNotFound, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"未完成初始化：{exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
