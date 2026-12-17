"""统一检查项。每项返回 [(类别, 位置, 原因)]，全部通过返回空列表。"""

import re
from pathlib import Path

from code_rules import code_deep_problems, file_nesting_depth
from common import ACTIVE_DIR, CODE_DIR, MEMORY, RULES_DIR
from secret_scan import SECRET_FILE, scan_text
from task_card import Card, card_problems

SKIP_PARTS = {".git", "vendor", "node_modules", "__pycache__", ".ruff_cache",
              ".local-auth", ".venv", "venv"}
WARN_DIRS = {".local-auth", "logs", "log", "tmp", ".cache", "runtime"}
REF_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".vue", ".html", ".css", ".sql")
STALE_DAYS = 90
DIR_FILE_LIMIT = 15
SKIP_FILES = {".gitkeep"}
CODE_SUFFIXES = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx", ".vue",
    ".css", ".scss", ".html", ".sh", ".sql", ".go", ".rs", ".java", ".php",
}
COMPONENT_SUFFIXES = {".vue", ".jsx", ".tsx"}
ALLOW_PASCAL = COMPONENT_SUFFIXES | {".php", ".java", ".cs", ".kt"}
BINARY_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz",
    ".exe", ".dll", ".xlsx", ".xls", ".docx", ".pptx", ".mp4", ".mp3", ".woff", ".woff2",
}
BAN_SUFFIX = re.compile(r"([_\- ](old|new|bak|copy|v\d+)|副本)$", re.IGNORECASE)
LOWER_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
PASCAL_NAME = re.compile(r"^[A-Z][A-Za-z0-9]*(\.[a-z0-9]+)?$")
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
MAX_BIG_BYTES = 2 * 1024 * 1024
MEMORY_FILES = (
    "00-项目总览与代码地图.md",
    "01-项目底线与避坑记录.md",
    "02-当前有效业务规则.md",
    "03-已取消与禁止恢复.md",
    "04-规则变更记录.md",
    "05-公共字段库.md",
    "06-待办想法池.md",
)
WEB_TOP = {"web", "backend", "scripts", "tests", "docs"}
WEB_SUB = {"views", "components", "composables", "utils", "router", "styles", "vendor"}
BACKEND_SUB = {"common", "modules", "channels"}
LAYER_BACKEND_SUB = {"api", "services", "storage", "channels"}
MODULE_NAME = re.compile(r"^[a-z][a-z0-9-]*$")
STATIC_DIRS = {"views", "components", "composables", "utils", "router", "styles",
               "vendor", "tests", "scripts", "docs", "assets"}
TEST_MARKS = {"test", "tests", "__tests__"}
ROOT_FILES = {"README.md", ".gitignore", ".gitattributes", ".env.example", "LICENSE", ".editorconfig",
              "pyproject.toml", "requirements.txt", "package.json", "package-lock.json",
              ".prettierrc", ".eslintrc", "tsconfig.json", "app.py", "main.py", "server.py"}
PY_ROOT_FILES = {"README.md", "pyproject.toml", "requirements.txt", ".gitignore", ".gitattributes",
                 ".env.example", "LICENSE", ".editorconfig"}
PY_TOPS = {"src", "tests", "scripts", "docs"}
WEB_ROOT_FILES = {"index.html", "main.js"}
DUNDER_FILES = {"__init__.py", "__main__.py"}


def markdown_links(path):
    """返回 (行号, 链接目标) 列表，跳过代码块和网址。"""
    in_block, found = False, []
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_block = not in_block
            continue
        if in_block:
            continue
        for match in LINK_RE.finditer(line):
            target = match.group(1).split("#")[0].strip()
            if target and not re.match(r"^[a-z]+://", target):
                found.append((number, target))
    return found


def doc_problems(root, cfg):
    problems = []
    limits = cfg["limits"]
    entry = root / "AGENTS.md"
    if not entry.is_file():
        return [("文档", "AGENTS.md", "缺入口文件")]
    size = entry.stat().st_size
    if size > limits["entry_bytes"]:
        problems.append(("文档", "AGENTS.md", f"入口 {size} 字节，超上限 {limits['entry_bytes']}，细节移到规则短篇"))
    topics = sorted((root / RULES_DIR).glob("*.md"))
    if not topics:
        problems.append(("文档", RULES_DIR, "没有规则短篇"))
    for topic in topics:
        size = topic.stat().st_size
        if size > limits["topic_bytes"]:
            where = f"{RULES_DIR}/{topic.name}"
            problems.append(("文档", where, f"{size} 字节，超单篇上限 {limits['topic_bytes']}"))
    for md in [entry, *topics]:
        where_prefix = md.relative_to(root).as_posix()
        for line, target in markdown_links(md):
            if (md.parent / target).exists() or (root / target).exists():
                continue
            problems.append(("死链", f"{where_prefix}:{line}", f"引用的文件不存在：{target}"))
    for name in MEMORY_FILES:
        if not (root / MEMORY / name).is_file():
            problems.append(("文档", f"{MEMORY}/{name}", "缺记忆库文件"))
    return problems


def rule_health_problems(root, read=None):
    """收尾/提交自动体检，无需额外 AI；冲突只报告，不自动选择。"""
    from memory_health import inspect
    return inspect(root, read)[0]


def card_problems_all(root, candidate=None):
    problems = []
    folder = root / ACTIVE_DIR
    if not folder.is_dir():
        return problems
    for path in sorted(folder.glob("任务单-*.md")):
        card = candidate if candidate and path == candidate.path else Card(path)
        for issue in card_problems(card):
            where = f"{ACTIVE_DIR}/{path.name}"
            problems.append(("任务单", where, issue))
    return problems


def all_targets(root):
    files = []
    for base in (CODE_DIR, MEMORY):
        folder = root / base
        if not folder.is_dir():
            continue
        for path in folder.rglob("*"):
            if not path.is_file():
                continue
            if set(path.relative_to(root).parts) & SKIP_PARTS or path.name in SKIP_FILES:
                continue
            files.append(path)
    return files


def name_problem(name):
    if name in DUNDER_FILES:
        return ""
    suffix = Path(name).suffix.lower()
    if BAN_SUFFIX.search(Path(name).stem) or suffix in {".bak", ".orig"}:
        return "不要用 _old、_new、_v2、_bak 这类补丁后缀"
    if suffix in ALLOW_PASCAL and PASCAL_NAME.match(name):
        return ""
    if not LOWER_NAME.match(name):
        return "文件名只用小写英文字母、数字、点、下划线或连字符（框架类文件可按框架惯例用大驼峰），不用中文和空格"
    return ""


def legacy_limit(rel, cfg):
    entry = (cfg.get("grandfathered") or {}).get(rel)
    return entry if isinstance(entry, dict) else {}


def build_baseline(root, cfg):
    """扫描现有代码区历史超标（超行数或超嵌套）文件，生成只减不增豁免基线字典。"""
    limits = cfg["limits"]
    baseline = {}
    resolved = root.resolve()
    for path in sorted(all_targets(root)):
        rel = path.resolve().relative_to(resolved).as_posix()
        if not rel.startswith(f"{CODE_DIR}/"):
            continue
        suffix = path.suffix.lower()
        if suffix not in CODE_SUFFIXES or path.stat().st_size > MAX_BIG_BYTES:
            continue
        entry = {}
        lines = len(path.read_bytes().splitlines())
        if lines > limits["max_lines"]:
            entry["max_lines"] = lines
        text = path.read_text(encoding="utf-8", errors="replace")
        nested = file_nesting_depth(suffix, text)
        if nested and nested[0] > limits["max_nesting"]:
            entry["max_nesting"] = nested[0]
        if entry:
            baseline[rel] = entry
    return baseline


def line_limit_problems(rel, lines, limit, allowed):
    if lines <= limit or (allowed and lines <= allowed):
        return []
    if allowed:
        return [("行数", rel, f"{lines} 行，超过登记的历史上限 {allowed}（历史超标文件只减不增）")]
    return [("行数", rel, f"{lines} 行，超上限 {limit}，拆小并清废代码")]


def file_problems(cfg, path, rel, parts):
    problems = []
    limits = cfg["limits"]
    legacy = legacy_limit(rel, cfg)
    size = path.stat().st_size
    suffix = path.suffix.lower()
    if parts[0] == CODE_DIR:
        if SECRET_FILE.match(path.name) and not path.name.endswith(".example"):
            problems.append(("凭据", rel, "密钥、凭据或本地数据库不许放进代码区"))
        if size > MAX_BIG_BYTES:
            problems.append(("大文件", rel, "代码区文件超过 2MB"))
        if len(parts) == 2:
            problems.append(("目录", rel, "2-代码区 根目录不放文件，放进具体工程或分层子目录"))
        if suffix in CODE_SUFFIXES:
            issue = name_problem(path.name)
            if issue:
                problems.append(("命名", rel, issue))
            lines = len(path.read_bytes().splitlines())
            allowed_lines = int(legacy.get("max_lines") or 0)
            problems += line_limit_problems(rel, lines, limits["max_lines"], allowed_lines)
    if size <= MAX_BIG_BYTES and suffix not in BINARY_SUFFIXES:
        text = path.read_text(encoding="utf-8", errors="replace")
        problems += scan_text(rel, text, cfg)
        if parts[0] == CODE_DIR:
            problems += code_deep_problems(
                rel, suffix, text, limits["max_nesting"], int(legacy.get("max_nesting") or 0)
            )
    return problems


def is_test_file(name, parts):
    return (bool(set(parts) & TEST_MARKS) or name.startswith("test_")
            or ".test." in name or ".spec." in name)


def root_file_ok(name, allowed):
    return name in allowed or name.endswith((".bat", ".sh", ".cmd"))


def web_dir_checks(rel, sub):
    name = sub[-1]
    if is_test_file(name, sub):
        return [f"{rel}：测试移到 tests/frontend/ 或 tests/backend/"]
    if Path(name).suffix.lower() in {".py", ".sql"}:
        return [f"{rel}：后端代码或脚本移到 backend/，独立工具移到 scripts/"]
    if len(sub) == 1:
        if name in WEB_ROOT_FILES:
            return []
        return [f"{rel}：网页根只放 index.html、main.js；页面放 web/views/，组件放 web/components/，样式放 web/styles/"]
    if sub[0] not in WEB_SUB:
        return [f"{rel}：web/ 下按 views/ components/ composables/ utils/ router/ styles/ vendor/ 分层"]
    return []


def web_fullstack_checks(rel, relative, layout):
    top, name = relative[0], relative[-1]
    if len(relative) == 1:
        return [] if root_file_ok(name, ROOT_FILES) else [f"{rel}：顶层只放 web/ backend/ scripts/ tests/ docs/"]
    if top not in WEB_TOP:
        return [f"{rel}：顶层只放 web/ backend/ scripts/ tests/ docs/，按职责归位"]
    if top == "web":
        return web_dir_checks(rel, relative[1:])
    if top == "backend":
        if is_test_file(name, relative[1:]):
            return [f"{rel}：测试移到 tests/backend/"]
        if name in DUNDER_FILES:
            return []
        if layout == "layer":
            if len(relative) == 2 or relative[1] not in LAYER_BACKEND_SUB:
                return [f"{rel}：后端按 api/ services/ storage/ channels/ 分层"]
            return []
        if len(relative) == 2 or relative[1] not in BACKEND_SUB:
            return [f"{rel}：后端按 common/ modules/<模块>/ channels/ 分层"]
        if relative[1] == "modules":
            if len(relative) < 4:
                return [f"{rel}：modules/ 下先按功能模块建子目录，如 modules/reports/service.py"]
            if not MODULE_NAME.match(relative[2]):
                return [f"{rel}：功能模块目录用英文小写短名（kebab-case），如 reports、video-analysis"]
    if top == "tests" and len(relative) >= 2 and relative[1] not in {"frontend", "backend"}:
        return [f"{rel}：测试按 tests/frontend/ 或 tests/backend/ 分"]
    return []


def web_static_checks(rel, relative, layout):
    top, name = relative[0], relative[-1]
    if is_test_file(name, relative) and top != "tests":
        return [f"{rel}：测试移到 tests/frontend/"]
    if len(relative) == 1:
        if root_file_ok(name, WEB_ROOT_FILES | ROOT_FILES):
            return []
        return [f"{rel}：根目录只放 index.html、main.js，其余按 views/ components/ styles/ 等分层"]
    if top not in STATIC_DIRS:
        return [f"{rel}：不在模板里，允许 views/ components/ composables/ utils/ router/ styles/ vendor/ tests/ scripts/ docs/ assets/"]
    if top == "tests" and len(relative) >= 2 and relative[1] != "frontend":
        return [f"{rel}：测试放 tests/frontend/"]
    return []


def python_tool_checks(rel, relative, layout):
    top, name = relative[0], relative[-1]
    if len(relative) == 1:
        return [] if root_file_ok(name, PY_ROOT_FILES) else [f"{rel}：源码放 src/<包名>/，测试放 tests/，工具放 scripts/，文档放 docs/"]
    if top not in PY_TOPS:
        return [f"{rel}：源码放 src/<包名>/，测试放 tests/，工具放 scripts/，文档放 docs/"]
    if top == "src" and len(relative) < 3:
        return [f"{rel}：源码放进 src/<包名>/ 里"]
    if top != "tests" and is_test_file(name, relative):
        return [f"{rel}：测试移到 tests/"]
    if top == "tests" and name.endswith(".py") and not (name.startswith("test_") or name == "conftest.py"):
        return [f"{rel}：测试文件用 test_ 开头（夹具放 conftest.py）"]
    return []


TEMPLATE_CHECKS = {
    "web-fullstack": web_fullstack_checks,
    "web-static": web_static_checks,
    "python-tool": python_tool_checks,
}


ROOT_ENTRIES = {"index.html", "main.js", "app.py", "main.py", "server.py"}


def layer_problem(rel, parts):
    """没选框架和模板时：源码、测试、工具别直接堆在工程根目录。"""
    if len(parts) != 3:
        return ""
    name = parts[-1]
    if Path(name).suffix.lower() not in CODE_SUFFIXES or name in ROOT_ENTRIES:
        return ""
    return "没定框架时按标准分层：前端、后端、功能模块、工具、测试、文档分开放，别把文件直接堆在工程根目录"


def structure_problems(root, cfg, targets):
    """按项目小卡里的 code_template 检查代码区落位；没选模板只拦根目录平铺。"""
    template = cfg.get("code_template") or ""
    checker = TEMPLATE_CHECKS.get(template)
    if not checker and template:
        return []
    slug = cfg.get("slug") or ""
    layout = cfg.get("code_layout") or "module"
    problems, resolved_root = [], root.resolve()
    for path in targets:
        if not path.is_file() or path.name in SKIP_FILES:
            continue
        try:
            rel = path.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            continue
        parts = rel.split("/")
        if set(parts) & SKIP_PARTS or parts[0] != CODE_DIR or len(parts) < 3:
            continue
        if parts[1] != slug:
            problems.append(("目录模板", rel, f"代码统一放 2-代码区/{slug}/ 下"))
            continue
        if not checker:
            message = layer_problem(rel, parts)
            if message:
                problems.append(("目录", rel, message))
            continue
        for message in checker(rel, parts[2:], layout):
            problems.append(("目录模板", rel, message))
    return problems


def dir_name_problems(root, cfg, targets):
    """代码区目录名用英文小写（kebab-case 或 snake_case），隐藏目录跳过。"""
    bad, resolved_root = {}, root.resolve()
    for path in targets:
        if not path.is_file():
            continue
        try:
            rel = path.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            continue
        parts = rel.split("/")
        if parts[0] != CODE_DIR or len(parts) < 3 or set(parts) & SKIP_PARTS:
            continue
        for index in range(2, len(parts) - 1):
            name = parts[index]
            if name.startswith(".") or MODULE_NAME.match(name) or LOWER_NAME.match(name):
                continue
            bad["/".join(parts[:index + 1])] = "/".join(parts[:index + 1])
    return [("命名", where, "目录名用英文小写（kebab-case 或 snake_case），不用大写、中文或空格") for where in sorted(bad)]


def target_problems(root, cfg, targets):
    problems = []
    resolved_root = root.resolve()
    for path in targets:
        if not path.is_file():
            continue
        try:
            rel = path.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            continue
        parts = rel.split("/")
        if len(parts) < 2 or set(parts) & SKIP_PARTS or parts[-1] in SKIP_FILES:
            continue
        if parts[0] not in (CODE_DIR, MEMORY):
            continue
        problems += file_problems(cfg, path, rel, parts)
    return problems
