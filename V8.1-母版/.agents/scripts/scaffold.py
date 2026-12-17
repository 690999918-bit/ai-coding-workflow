"""安装器和独立副本共用的客户端钩子、文件清单及代码骨架。"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
TEMPLATES = {
    "framework": "框架项目（按 ThinkPHP/Vue/FastAPI 等框架官方目录，只做通用检查）",
    "web-static": "纯网页",
    "web-fullstack": "前后端分开",
    "python-tool": "Python 工具",
    "none": "自定义（只按通用规则分层）",
}
VENV_MARKS = (".venv", "/venv/", "\\venv\\")
CACHE_DIRS = {"__pycache__", ".ruff_cache", ".pytest_cache", ".mypy_cache"}
PRIVATE_RUNTIME_MARKS = (".cache", "codex-runtimes", *VENV_MARKS)
HOOK_SNIPPET = (
    ' -B -X utf8 -c "import pathlib,runpy;'
    "M='1-\\u4e2d\\u6587\\u8bb0\\u5fc6\\u5e93/00-\\u9879\\u76ee\\u603b\\u89c8\\u4e0e\\u4ee3\\u7801\\u5730\\u56fe.md';"
    "T='00-\\u6807\\u51c6\\u9879\\u76ee\\u6837\\u677f';"
    "p=pathlib.Path.cwd().resolve();"
    "r=next((d for d in (p,*p.parents) if (d/M).is_file() or (d/'.git').exists() or d.name==T),None);"
    "s=r/'.agents/scripts/context_hook.py' if r and r.name!=T and (r/M).is_file() else None;"
    "runpy.run_path(str(s),run_name='__main__') if s and s.is_file() else print('{}')"
    '"'
)
SLUG_RE = re.compile(r"^[a-z][a-z0-9-]*$")


def _probe_python(cmd_args):
    """校验 Python >= 3.12 并解析底层基础解释器路径，避免把临时虚拟环境写死进钩子。"""
    code = (
        "import pathlib,sys;"
        "sys.exit(1) if sys.version_info<(3,12) else "
        "print(pathlib.Path(getattr(sys,'_base_executable',sys.executable)).resolve().as_posix())"
    )
    try:
        res = subprocess.run([*cmd_args, "-c", code], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    base = res.stdout.strip() if res.returncode == 0 else ""
    return base if base and Path(base).is_file() else ""


def _fallback_pythons():
    home = Path.home()
    candidates = [
        *(home / f"AppData/Local/Programs/Python/Python31{v}/python.exe" for v in (4, 3, 2)),
        *(Path(f"C:/Python31{v}/python.exe") for v in (4, 3, 2)),
        *(Path(f"C:/Program Files/Python31{v}/python.exe") for v in (4, 3, 2)),
        home / ".local/bin/python3.12",
        home / ".local/bin/python3",
        home / ".cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe",
    ]
    return [p for p in candidates if p.is_file()]


def resolve_hook_python():
    """选择双端客户端都能直接启动的稳定 Python 命令，过滤 WindowsApps 空壳与临时 .venv。"""
    override = (os.environ.get("V8_HOOK_PYTHON") or os.environ.get(f"V{7}_HOOK_PYTHON", "")).strip()
    if override:
        return override
    venv_base = ""
    candidates = (("python3.12", ["python3.12"]), ("python3.13", ["python3.13"]), ("python3.14", ["python3.14"]), ("python3", ["python3"]),
                  ("python", ["python"]), ("py -3", ["py", "-3"]))
    for label, cmd_args in candidates:
        found = shutil.which(cmd_args[0])
        if not found or "windowsapps" in found.lower():
            continue
        # Windows 不会给已有 .12 后缀的命令自动补 .exe。
        base_exe = _probe_python([found, *cmd_args[1:]])
        if not base_exe:
            continue
        low = found.lower()
        if any(mark in low for mark in VENV_MARKS):
            venv_base = venv_base or f'"{base_exe}"'
            continue
        if any(mark in low for mark in PRIVATE_RUNTIME_MARKS):
            return f'"{base_exe}"'
        return label
    if venv_base:
        return venv_base
    for path in _fallback_pythons():
        base_exe = _probe_python([str(path)])
        if base_exe:
            return f'"{base_exe}"'
    base_exe = _probe_python([sys.executable]) or Path(sys.executable).resolve().as_posix()
    return f'"{base_exe}"'


def build_adapters():
    cmd = resolve_hook_python() + HOOK_SNIPPET
    primary = {"type": "command", "command": cmd, "timeout": 10}
    wrap = {"hooks": [dict(primary)]}
    guarded_tool = {"matcher": "run_command", "hooks": [dict(primary)]}
    return {
        ".agents/hooks.json": {"v8-context": {
            "SessionStart": [dict(primary)],
            "PreInvocation": [dict(primary)],
            "PreToolUse": [guarded_tool],
            "Stop": [dict(primary)],
        }},
        ".codex/hooks.json": {"hooks": {
            "SessionStart": [wrap],
            "UserPromptSubmit": [wrap],
            "PreToolUse": [{"matcher": "^Bash$", "hooks": [dict(primary)]}],
            "PostToolUse": [wrap],
            "PreCompact": [wrap],
            "Stop": [wrap],
        }},
        ".claude/settings.json": {"hooks": {
            "SessionStart": [wrap],
            "UserPromptSubmit": [wrap],
            "PreToolUse": [{"matcher": "Bash", "hooks": [dict(primary)]}],
            "PostToolUse": [wrap],
            "PreCompact": [wrap],
            "Stop": [wrap],
        }},
    }


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def dump_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def template_files(slug, template, layout):
    """生成项目相对路径和内容，安装与中断恢复使用同一份结果。"""
    if template in ("none", "framework", ""):
        return {}
    if template not in TEMPLATES or not SLUG_RE.fullmatch(slug):
        raise SystemExit("模板或项目英文标识不合法")
    skeleton = TEMPLATES_DIR / template
    if not skeleton.is_dir():
        raise SystemExit(f"找不到模板骨架：{skeleton}")
    prefix = f"2-代码区/{slug}/"
    layered = template == "web-fullstack" and layout == "layer"
    files = {}
    for src in sorted(skeleton.rglob("*")):
        if not src.is_file() or any(p in CACHE_DIRS for p in src.parts):
            continue
        rel = src.relative_to(skeleton)
        if layered and rel.parts[:2] in (("backend", "common"), ("backend", "modules")):
            continue
        files[prefix + rel.as_posix()] = src.read_bytes()
    if layered:
        for name in ("api", "services", "storage"):
            files[f"{prefix}backend/{name}/.gitkeep"] = b""
    if template == "python-tool":
        package = slug.replace("-", "_")
        files[f"{prefix}src/{package}/__init__.py"] = f'"""{slug} 包入口。"""\n'.encode("utf-8")
        project = prefix + "pyproject.toml"
        files[project] = files[project].replace(b'name = "demo_project"', f'name = "{package}"'.encode())
    return files


def materialize_template(target, slug, template, layout):
    """把选中的代码区骨架写入新工程，返回说明文字。"""
    files = template_files(slug, template, layout)
    for rel, content in files.items():
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        with dst.open("xb") as handle:
            handle.write(content)
    return f"代码区模板：{TEMPLATES[template]}，骨架已放进 2-代码区/{slug}/（{len(files)} 个文件）"
