"""检查结果缓存：全仓受检文件（含根目录、测试数据区、运行环境、代码区、记忆库、规则）未变时沿用上次通过结论。"""

import hashlib
import json
from datetime import datetime
from pathlib import Path

from checks import MAX_BIG_BYTES, SKIP_FILES, SKIP_PARTS
from common import HANDOFF_DIR

CACHE = Path(".agents/check-cache.json")
IGNORE_DIRS = SKIP_PARTS | {".codex"}
IGNORE_RELS = {".agents/check-cache.json", ".agents/manifest.json"}


def _files(root):
    names = []
    handoff_prefix = f"{HANDOFF_DIR}/"
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name in SKIP_FILES:
            continue
        rel = path.relative_to(root).as_posix()
        parts = rel.split("/")
        if set(parts) & IGNORE_DIRS or rel in IGNORE_RELS or rel.startswith(handoff_prefix):
            continue
        if parts[0] == ".agents" and rel != ".agents/project.json" and not rel.startswith(".agents/scripts/"):
            continue
        names.append(rel)
    return sorted(set(names))


def inputs_fingerprint(root):
    digest = hashlib.sha256()
    for rel in _files(root):
        path = root / rel
        if not path.is_file():
            continue
        stat = path.stat()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        if stat.st_size > MAX_BIG_BYTES:
            digest.update(f"big:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8"))
        else:
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def load_cache(root):
    path = root / CACHE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_pass(root):
    path = root / CACHE
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"fingerprint": inputs_fingerprint(root),
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def clear_cache(root):
    path = root / CACHE
    if path.exists():
        path.unlink()


def same_as_passed(root):
    cached = load_cache(root)
    return bool(cached.get("fingerprint")) and cached["fingerprint"] == inputs_fingerprint(root)
