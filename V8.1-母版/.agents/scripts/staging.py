"""暂存区版本核对，部分暂存时只在临时目录还原对应文件。"""

import hashlib
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from checks import MEMORY_FILES, dir_name_problems, structure_problems, target_problems
from common import ACTIVE_DIR, ARCHIVE_DIR, CODE_DIR, MARKER, MEMORY, RULES_DIR, git_bin
from risk import changed_files
from secret_scan import outside_problems
from task_card import Card, active_cards, card_problems, duplicate_problems

DEPENDENCY_DIRS = ("node_modules", ".venv", "venv", "vendor")


def _git(root, *args, data=None):
    try:
        result = subprocess.run([git_bin(), *args], cwd=root, capture_output=True,
                                input=data, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"无法核对 Git 暂存区，请检查仓库和暂存状态：{exc}") from exc
    return result.stdout


def index_changes(root):
    """含删除和改名两端，保留文件模式及新旧对象编号。"""
    parts = _git(root, "diff", "--cached", "--no-renames", "--raw", "--no-abbrev", "-z").split(b"\0")
    return {name.decode("utf8"): info for info, name in zip(parts[::2], parts[1::2])}


def merge_in_progress(root):
    if not (root / ".git").exists():
        return False
    path = _git(root, "rev-parse", "--git-path", "MERGE_HEAD").decode("utf8").strip()
    return (root / path).is_file()


def index_card_problems(root):
    raw = _git(root, "ls-files", "-z", "--", ACTIVE_DIR, ARCHIVE_DIR)
    paths = (Path(name) for name in raw.decode("utf8").split("\0"))
    return duplicate_problems(p for p in paths if p.name.startswith("任务单-") and p.suffix == ".md")


def export_index(root, snapshot):
    """只导出索引中的文件，未暂存和未跟踪文件不能替提交版本通过快查。"""
    _git(root, "checkout-index", "--all", "--prefix=" + snapshot.as_posix() + "/")


def _code_dep_parents(root, slug):
    if not slug:
        return []
    proj_rel = Path(CODE_DIR) / slug
    proj_dir = root / proj_rel
    if not proj_dir.is_dir():
        return [proj_rel]
    children = [proj_rel / c.name for c in sorted(proj_dir.iterdir())
                if c.is_dir() and not c.is_symlink() and not c.name.startswith(".")]
    return [proj_rel, *children]


def _dep_candidates(root, cfg):
    """收集常见本地依赖目录及配置项（只限标准第三方依赖目录，不挂载业务源码）。"""
    parents = [Path("."), *_code_dep_parents(root, (cfg.get("slug") or "").strip())]
    found = [parent / name for parent in parents for name in DEPENDENCY_DIRS]
    for custom in cfg.get("snapshot_deps") or []:
        rel = Path(custom.strip().replace("\\", "/").strip("/"))
        if rel.parts and not rel.is_absolute() and ".." not in rel.parts:
            found.append(rel)
    return list(dict.fromkeys(found))


def _link_dir(source, target):
    if os.name == "nt":
        res = subprocess.run(["cmd", "/c", "mklink", "/J", str(target), str(source)],
                             capture_output=True, timeout=15, check=False)
        return res.returncode == 0
    try:
        os.symlink(source, target, target_is_directory=True)
    except OSError:
        return False
    return True


def mount_snapshot_deps(root, snapshot, cfg):
    """为暂存快照挂载本地未跟踪依赖目录（如 node_modules/.venv），不覆盖已跟踪文件。"""
    links = []
    for rel in _dep_candidates(root, cfg):
        source = root / rel
        target = snapshot / rel
        if not source.is_dir() or target.exists() or not target.parent.is_dir():
            continue
        if _link_dir(source.resolve(), target):
            links.append(target)
    return links


def _unlink_one(link):
    try:
        if os.name == "nt":
            os.rmdir(link)
        else:
            link.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def unmount_snapshot_deps(links):
    """清理前先解除快照目录联接/符号链接，绝不触碰原项目真实依赖。"""
    for link in reversed(links or []):
        _unlink_one(link)


def _unstaged(root):
    raw = _git(root, "diff", "--no-renames", "--name-only", "-z")
    return set(raw.decode("utf8").split("\0")) - {""}


def staged_review_problems(root, changes, key=None):
    """代码与中高风险单一同暂存时，合并和缓存命中也要核对复审结论。"""
    if not any(name.startswith(CODE_DIR + "/") for name in changes):
        return []
    for name, info in changes.items():
        if info.endswith(b" D") or not name.startswith(f"{ACTIVE_DIR}/任务单-") or not name.endswith(".md"):
            continue
        card = Card(root / name)
        if card.meta.get("风险") not in {"中", "高"}:
            continue
        if key and key != card.key:
            return [("任务单", card.key, "暂存的中高风险任务单与提交编号不一致")]
        if card.status != "待验收" or card_problems(card):
            return [("任务单", card.key, "中高风险任务须独立复审通过并转待验收，再提交")]
    return []


def commit_card_problems(root, card, changes):
    """普通任务可沿用已入库且未改的原单，中高风险须一并提交复审记录。"""
    name = card.path.relative_to(root).as_posix()
    if not _git(root, "ls-files", "-z", "--", name) or name in _unstaged(root):
        return [("任务单", card.key, "请将对应任务单的最新版本一起暂存")]
    if card.status == "已归档" and any(p.startswith(CODE_DIR + "/") for p in changes):
        return [("任务单", card.key, "已归档任务单不能用于新的代码改动")]
    if card.meta.get("风险") in {"中", "高"}:
        if card.status not in {"待验收", "已归档"} or card_problems(card):
            return [("任务单", card.key, "中高风险任务须独立复审通过并转待验收，再提交")]
        if name not in changes:
            return [("任务单", card.key, "中高风险任务须将本次复审通过的任务单一起暂存")]
    return staged_review_problems(root, changes, card.key)


def _protected(cfg, paths):
    prefixes = [p.strip().replace("\\", "/").strip("/") for p in cfg.get("protected_paths", [])]
    return sorted(name for name in paths if any(p and (name == p or name.startswith(p + "/")) for p in prefixes))


def review_version(root, cfg, changes=None, allow_unprotected_staged=False):
    """只绑定受保护路径的暂存差异，更新任务单本身不会使复审失效。"""
    if not cfg.get("protected_paths"):
        return ""
    if changes is None:
        work = changed_files(root)
        if work is None:
            raise ValueError("已设受保护路径，须在 Git 仓库内核对。")
        changes = index_changes(root)
        # 若开发者已显式暂存本单文件且完全不涉及受保护路径，允许低风险单独立收尾，不被他人未暂存文件卡死。
        if allow_unprotected_staged and changes and not _protected(cfg, changes):
            return ""
        pending = _protected(cfg, (set(work) - changes.keys()) | _unstaged(root))
        if pending:
            raise ValueError(f"受保护路径 {pending[0]} 有未暂存改动，核对范围后先暂存本次版本。")
    hits = _protected(cfg, changes)
    if not hits:
        return ""
    digest = hashlib.sha256()
    for name in hits:
        digest.update(name.encode("utf8") + b"\0" + changes[name] + b"\0")
    return digest.hexdigest()


def protected_problems(root, cfg, changes=None, key=None):
    """暂存检查核版本，提交说明再核同一任务编号。"""
    try:
        version = review_version(root, cfg, changes)
    except ValueError as exc:
        return [("受保护路径", "Git", str(exc))]
    if not version:
        return []
    for card in active_cards(root):
        if key and card.key != key:
            continue
        if card.status != "待验收" or card.meta.get("风险") not in {"中", "高"} or card_problems(card):
            continue
        if card.meta.get("送审版本") != version:
            continue
        if changes is None:
            return []
        name = card.path.relative_to(root).as_posix()
        if name in changes and name not in _unstaged(root) and not changes[name].endswith(b" D"):
            return []
    return [("受保护路径", key or "Git", "须暂存本次中高风险任务单，独立复审通过并转待验收，编号和版本须一致")]


def file_checks(root, cfg, files):
    return (target_problems(root, cfg, files) + structure_problems(root, cfg, files)
            + dir_name_problems(root, cfg, files))


def _deleted_core_problems(deleted):
    required = {"AGENTS.md", "GEMINI.md", "CLAUDE.md", MARKER.as_posix(),
                *(f"{MEMORY}/{name}" for name in MEMORY_FILES)}
    problems = []
    for name in sorted(deleted):
        if name in required or (name.startswith(f"{RULES_DIR}/") and name.endswith(".md")):
            problems.append(("暂存", name, "核心入口、规则、项目小卡或记忆库基础文件不可从版本库删除"))
        elif name.startswith(f"{ACTIVE_DIR}/任务单-") and name.endswith(".md"):
            # 正常归档会同时在历史归档目录新增同名任务单；单独删除在途任务单才拦截。
            problems.append(("暂存", name, "在途任务单不可直接从版本库删除，验收后请用 ledger.py archive 归档"))
    return problems


def staged_checks(root, cfg, changes, cached):
    deleted = {name for name, info in changes.items() if info.endswith(b" D")}
    archived_moves = {
        name for name in deleted
        if name.startswith(f"{ACTIVE_DIR}/任务单-")
        and f"{MEMORY}/历史归档/{Path(name).name}" in changes
    }
    present = set(changes) - deleted
    unstaged = _unstaged(root)
    if MARKER.as_posix() in unstaged:
        return False, [("暂存", MARKER.as_posix(), "项目小卡未暂存，请先核对检查配置")]
    partial = unstaged & present
    index_only_delete = any((root / name).exists() for name in deleted)
    if any(name.startswith((MEMORY + "/", RULES_DIR + "/")) or name in ("AGENTS.md", MARKER.as_posix())
           for name in partial):
        return False, [("暂存", "规则或记忆", "暂存版与工作区不同，请核对这部分差异后再提交")]
    files = [root / name for name in sorted(present - partial)]
    problems = (index_card_problems(root) + _deleted_core_problems(deleted - archived_moves)
                + outside_problems(root, cfg, files)
                + staged_review_problems(root, changes)
                + protected_problems(root, cfg, changes))
    if not partial and not index_only_delete and not problems and cached:
        return True, []
    problems += file_checks(root, cfg, files)
    if partial:
        names = b"".join(name.encode("utf8") + b"\0" for name in sorted(partial))
        with TemporaryDirectory() as folder:
            snapshot = Path(folder).resolve()
            _git(root, "checkout-index", "--prefix=" + snapshot.as_posix() + "/", "-z", "--stdin", data=names)
            paths = [snapshot / name for name in sorted(partial)]
            problems += outside_problems(snapshot, cfg, paths) + file_checks(snapshot, cfg, paths)
    return False, problems
