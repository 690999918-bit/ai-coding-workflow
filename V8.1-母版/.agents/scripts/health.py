"""提醒类体检：文档死链与过期、运行数据目录、单目录过密、模块未登记。只提醒不挡提交。"""

import ast
import os
import re
from datetime import datetime
from pathlib import Path

from checks import (CODE_DIR, CODE_SUFFIXES, DIR_FILE_LIMIT, MEMORY, MEMORY_FILES,
                    REF_SUFFIXES, SKIP_FILES, SKIP_PARTS, STALE_DAYS, WARN_DIRS, all_targets,
                    markdown_links)
from code_rules import silent_except_warnings


def _rel(root, path):
    return path.resolve().relative_to(root.resolve()).as_posix()


def doc_health_warnings(root, cfg):
    """文档体检：找不到的文件、死链、长期没更新。只提醒，不挡提交。"""
    warnings, code_root = [], root / CODE_DIR / (cfg.get("slug") or "")
    resolved = root.resolve()
    names = set()
    for base in (root / CODE_DIR, root / MEMORY):
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or set(path.relative_to(resolved).parts) & SKIP_PARTS:
                continue
            names.add(path.name)
    docs = [p for p in code_root.rglob("docs/*.md") if p.is_file()] if code_root.is_dir() else []
    memory_md = [root / MEMORY / name for name in MEMORY_FILES if (root / MEMORY / name).is_file()]
    now, reported = datetime.now().timestamp(), set()
    for md in [*docs, *memory_md]:
        rel = _rel(root, md)
        text = md.read_text(encoding="utf-8", errors="replace")
        for line, target in markdown_links(md):
            if not ((md.parent / target).exists() or (root / target).exists() or (code_root / target).exists()):
                warnings.append(("文档体检", f"{rel}:{line}", f"链接指向的文件不存在：{target}"))
        for raw in re.findall(r"`([A-Za-z0-9_./-]+)`", text):
            if not raw.endswith(REF_SUFFIXES) or "*" in raw or "<" in raw:
                continue
            if (md.parent / raw).exists() or (root / raw).exists() or (code_root / raw).exists():
                continue
            if Path(raw).name in names or (rel, raw) in reported:
                continue
            reported.add((rel, raw))
            warnings.append(("文档体检", rel, f"文档里提到的文件全仓找不到：{raw}"))
        if now - md.stat().st_mtime > STALE_DAYS * 86400:
            warnings.append(("文档体检", rel, f"超过 {STALE_DAYS} 天没更新，核对是否还准"))
    return warnings


def runtime_dir_warnings(root):
    """代码区里出现浏览器缓存、日志、临时目录等运行数据时提醒。"""
    warnings, code = [], root / CODE_DIR
    if not code.is_dir():
        return warnings
    for current, dirs, _ in os.walk(code):
        folder = Path(current)
        for name in list(dirs):
            if name in WARN_DIRS:
                warnings.append(("运行数据", _rel(root, folder / name),
                                 "运行数据或缓存不该放代码区，移到独立运行目录并加入忽略清单"))
                dirs.remove(name)
            elif name in SKIP_PARTS:
                dirs.remove(name)
    return warnings


def density_warnings(root):
    """单个目录代码文件超过 15 个只提醒，不硬拦。"""
    warnings, counts = [], {}
    for path in all_targets(root):
        if path.suffix.lower() in CODE_SUFFIXES:
            counts.setdefault(path.parent, []).append(path)
    for folder, files in sorted(counts.items()):
        if len(files) > DIR_FILE_LIMIT:
            warnings.append(("目录密度", _rel(root, folder), f"{len(files)} 个代码文件，超 {DIR_FILE_LIMIT} 个，按模块分目录"))
    return warnings


def module_map_warnings(root, cfg):
    """按模块布局时，modules/ 下新建的模块要登记在项目地图里。"""
    if (cfg.get("code_template") or "") != "web-fullstack":
        return []
    if (cfg.get("code_layout") or "module") != "module":
        return []
    slug = cfg.get("slug") or ""
    modules_dir = root / CODE_DIR / slug / "backend" / "modules"
    if not modules_dir.is_dir():
        return []
    folders = [p.name for p in modules_dir.iterdir()
               if p.is_dir() and not p.name.startswith(".") and p.name != "vendor"]
    if not folders:
        return []
    map_text = (root / MEMORY / "00-项目总览与代码地图.md").read_text(encoding="utf-8", errors="replace")
    warnings = []
    for name in folders:
        if not re.search(rf"(?<![a-z0-9-]){re.escape(name)}(?![a-z0-9-])", map_text):
            warnings.append(("模块登记", f"{CODE_DIR}/{slug}/backend/modules/{name}",
                             "这个模块没在 00-项目总览与代码地图.md 的功能模块表登记"))
    return warnings


def long_function_warnings(root, max_lines=60):
    """Python 函数超过 60 行或静默吞异常时提醒，不硬拦。"""
    warnings = []
    for path in all_targets(root):
        if path.suffix.lower() != ".py":
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        rel = _rel(root, path)
        warnings += silent_except_warnings(rel, tree)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            span = (getattr(node, "end_lineno", node.lineno) or node.lineno) - node.lineno + 1
            if span > max_lines:
                warnings.append(("代码风格", f"{rel}:{node.lineno}",
                                 f"函数 {node.name} 有 {span} 行，超过 {max_lines} 行，考虑拆小"))
    return warnings


def frontend_module_warnings(root, cfg):
    """按模块布局的前后端项目，web/views/ 下直接平铺多个页面文件时提醒按模块分子目录。"""
    if (cfg.get("code_template") or "") != "web-fullstack" or (cfg.get("code_layout") or "module") != "module":
        return []
    views_dir = root / CODE_DIR / (cfg.get("slug") or "") / "web" / "views"
    if not views_dir.is_dir():
        return []
    flat = [p.name for p in views_dir.iterdir() if p.is_file() and p.name not in SKIP_FILES]
    if len(flat) <= 1:
        return []
    return [("模块分层", _rel(root, views_dir),
             f"按模块布局时建议把 {len(flat)} 个平铺页面放进 web/views/<模块>/ 子目录")]


from risk import change_warnings


def memory_placeholder_warnings(root):
    map_path = root / MEMORY / "00-项目总览与代码地图.md"
    if map_path.is_file() and "待填" in map_path.read_text(encoding="utf-8", errors="replace"):
        return [("地图待填", f"{MEMORY}/00-项目总览与代码地图.md",
                 "项目地图还有“待填”项，开工前先补项目名、英文标识和模块")]
    return []


def configuration_warnings(root, cfg):
    warnings = []
    if not cfg["check_cmd"].strip():
        warnings.append(("项目配置", "check_cmd", "未配置项目快查，本次未运行项目测试"))
    if not cfg["protected_paths"]:
        warnings.append(("项目配置", "protected_paths", "未配置受保护路径，尚未登记明确关键路径，仍按 V8 默认风险规则判断"))
    elif not (root / ".git").exists():
        warnings.append(("受保护路径", "无 Git", "仅做离线检查，提交保护未生效"))
    return warnings


def all_warnings(root, cfg):
    return (doc_health_warnings(root, cfg) + runtime_dir_warnings(root) + density_warnings(root)
            + module_map_warnings(root, cfg) + frontend_module_warnings(root, cfg)
            + long_function_warnings(root) + memory_placeholder_warnings(root) + change_warnings(root))
