"""项目定位、配置读取与跨平台工具探测。"""

import json
import shutil
import sys
from pathlib import Path

if sys.version_info < (3, 12):
    raise SystemExit("V8.0 需要 Python 3.12 或更新版本；请由开发 AI 配置兼容解释器。")

MARKER = Path(".agents/project.json")
MEMORY = "1-中文记忆库"
ACTIVE_DIR = f"{MEMORY}/正在干的活"
ARCHIVE_DIR = f"{MEMORY}/历史归档"
HANDOFF_DIR = f"{MEMORY}/会话交接"
CODE_DIR = "2-代码区"
RULES_DIR = "规则"

DEFAULTS = {
    "version": "8.1.0",
    "name": "未命名项目",
    "slug": "unnamed",
    "code_template": "",
    "code_layout": "module",
    "framework": "",
    "limits": {
        "max_lines": 500,
        "max_nesting": 3,
        "entry_bytes": 6144,
        "topic_bytes": 4096,
    },
    "banned_words": [],
    "protected_paths": [],
    "grandfathered": {},
    "check_cmd": "",
    "isolate_check": False,
    "snapshot_deps": [],
}


class ProjectNotFound(Exception):
    """当前目录不在任何 V8.0 项目里。"""


def find_root(start=None):
    path = Path(start or Path.cwd()).resolve()
    for folder in (path, *path.parents):
        if (folder / MARKER).is_file():
            return folder
        if (folder / ".agents/manifest.json").is_file():
            raise ProjectNotFound("缺少 .agents/project.json，请从本项目的 Git 记录或备份恢复")
    raise ProjectNotFound("找不到项目根目录（缺 .agents/project.json），请在项目内运行")


def read_project_card(root):
    """先校验项目原始配置，升级时不把默认值写进用户配置。"""
    hint = "请从本项目的 Git 记录或备份恢复 .agents/project.json"
    try:
        raw = json.loads((Path(root) / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProjectNotFound(f"项目小卡缺失或无法读取，{hint}（{exc}）") from exc
    if not isinstance(raw, dict) or not raw.get("name") or not raw.get("slug"):
        raise ProjectNotFound(f"项目小卡缺少名称或英文标识，{hint}")
    paths = raw.get("protected_paths", [])
    if not isinstance(paths, list) or any(not isinstance(p, str) or not p.strip() for p in paths):
        raise ProjectNotFound(f"protected_paths 应为路径列表，{hint}")
    if not isinstance(raw.get("check_cmd", ""), str) or not isinstance(raw.get("limits", {}), dict):
        raise ProjectNotFound(f"check_cmd 或 limits 格式错误，{hint}")
    if not isinstance(raw.get("isolate_check", False), bool):
        raise ProjectNotFound(f"isolate_check 必须为布尔值，{hint}")
    deps = raw.get("snapshot_deps", [])
    if not isinstance(deps, list) or any(not isinstance(p, str) or not p.strip() for p in deps):
        raise ProjectNotFound(f"snapshot_deps 应为路径列表，{hint}")
    return raw


def load_config(root):
    raw = read_project_card(root)
    limits = {**DEFAULTS["limits"], **raw.get("limits", {})}
    return {**DEFAULTS, **raw, "limits": limits}


def start_hint(root):
    """只读识别原件、待初始化副本和未完成的初始化。"""
    if (root / ".agents/upgrade-transaction.json").exists():
        return "升级事务未完成。停止开发，关闭其他升级进程后使用新版 install.py recover 恢复。"
    path = root / ".agents/manifest.json"
    if not path.is_file():
        return "安装记录缺失，请先核对项目并恢复 .agents/manifest.json。"
    try:
        manifest = json.loads(path.read_text("utf8"))
    except (OSError, ValueError):
        return "安装记录异常，先核对原项目并恢复 .agents/manifest.json。"
    if not isinstance(manifest, dict) or not manifest.get("files"):
        return "安装记录格式异常，请核对 .agents/manifest.json。"
    if not manifest.get("seed"):
        return ""
    if root.name.casefold() in ("v8.1-母版", "v8.0-母版", f"v{7}-母版"):
        return f"这里是 {root.name}，禁止在原件内开发。请复制、改名后打开副本。"
    if manifest.get("initializing"):
        return "初始化中断。开发前由 AI 在项目根目录无参数重跑 .agents/scripts/bootstrap.py，保留已有改动。"
    return ("新项目副本。先读 AGENTS.md。咨询只读。收到开发需求后由 AI 先执行 "
            ".agents/scripts/bootstrap.py，自动选择英文标识、模板和目标，成功后再建单。")


def rel(root, path):
    return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()


def git_bin():
    """定位可用的 git 可执行文件，兼容未将 Git 写入全局 PATH 的客户端环境。"""
    found = shutil.which("git")
    if found:
        return found
    home = Path.home()
    candidates = (
        home / ".cache/codex-runtimes/codex-primary-runtime/dependencies/native/git/cmd/git.exe",
        Path("C:/Program Files/Git/cmd/git.exe"),
        home / "AppData/Local/Programs/Git/cmd/git.exe",
    )
    for item in candidates:
        if item.is_file():
            return str(item)
    return "git"
