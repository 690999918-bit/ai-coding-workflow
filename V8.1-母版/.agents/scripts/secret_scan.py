"""凭据、敏感词与密钥文件名扫描（全仓与暂存通用）。"""

import re

SECRET_RULES = (
    ("私钥", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("云端密钥", re.compile(r"\b(?:AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{36}|sk-[A-Za-z0-9]{20,})\b")),
    ("疑似硬编码口令", re.compile(
        r"(?i)\b[a-z0-9_]*(?:password|passwd|secret|token|api_key|apikey)\b\s*[:=]\s*['\"][^'\"$\s{}<>]{6,}['\"]"
    )),
)
SECRET_FILE = re.compile(r"(?i)^(\.env(\..+)?|id_rsa|.*\.(pem|key|db|sqlite|sqlite3|p12|pfx))$")


def scan_text(rel, text, cfg):
    problems = []
    for word in cfg.get("banned_words") or []:
        if word and word in text:
            problems.append(("敏感词", rel, f"出现禁用词：{word}"))
    name = rel.rsplit("/", 1)[-1]
    in_test = "/tests/" in f"/{rel}" or name.startswith("test_") or name == "conftest.py"
    for category, pattern in SECRET_RULES:
        if in_test and category == "疑似硬编码口令":
            continue
        if pattern.search(text):
            problems.append(("凭据", rel, f"发现{category}，删掉再提交；确实需要请先问负责人"))
    return problems


def outside_targets(root):
    """收集全量检查需额外扫描凭据与禁词的非代码区文件（跳过本地未跟踪的根目录密钥文件）。"""
    from checks import SKIP_FILES, SKIP_PARTS
    from common import RULES_DIR

    targets = []
    for folder_name in (RULES_DIR, "3-测试数据区", "4-运行环境管理"):
        folder = root / folder_name
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.name in SKIP_FILES:
                continue
            if set(path.relative_to(root).parts) & SKIP_PARTS:
                continue
            targets.append(path)
    for path in sorted(root.iterdir()):
        if not path.is_file() or path.name in SKIP_FILES:
            continue
        # 本地运行用的根目录 .env / *.db 已在 .gitignore 忽略，仅在暂存时硬拦，全量检查不误报。
        if SECRET_FILE.match(path.name) and not path.name.endswith(".example"):
            continue
        targets.append(path)
    return targets


def outside_problems(root, cfg, targets):
    """暂存文件里不在代码区和记忆库的（根目录、规则、测试数据区等）也要查凭据和敏感词。"""
    from checks import BINARY_SUFFIXES, CODE_DIR, MAX_BIG_BYTES, MEMORY, SKIP_FILES, SKIP_PARTS
    problems, resolved_root = [], root.resolve()
    for path in targets:
        if not path.is_file():
            continue
        try:
            rel = path.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            continue
        parts = rel.split("/")
        if parts[0] in (CODE_DIR, MEMORY, ".agents") or set(parts) & SKIP_PARTS:
            continue
        if path.name in SKIP_FILES or path.stat().st_size > MAX_BIG_BYTES:
            continue
        if SECRET_FILE.match(path.name) and not path.name.endswith(".example"):
            problems.append(("凭据", rel, "密钥、凭据或本地数据库不许提交"))
            continue
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        problems += scan_text(rel, text, cfg)
    return problems
