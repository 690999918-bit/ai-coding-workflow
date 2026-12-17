"""代码与模块精准定位：按关键词直接给出文件路径与函数/类起止行号，省去整篇读大文件。

用法（项目根目录）：
  python -B -X utf8 .agents/scripts/locate.py              查看代码区目录概览与文件数
  python -B -X utf8 .agents/scripts/locate.py <关键词>     定位模块地图、文件名、函数/类/接口行号
"""

import argparse
import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from checks import CODE_SUFFIXES, SKIP_FILES, SKIP_PARTS
from code_rules import JS_SUFFIXES, _js_tokens, _skip_func_header, _skip_group
from common import ACTIVE_DIR, CODE_DIR, MEMORY, ProjectNotFound, find_root, load_config
from task_card import active_cards

JS_SYMBOL_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?"
    r"(?:async\s+function\s+([A-Za-z0-9_$]+)|function\s+([A-Za-z0-9_$]+)|"
    r"class\s+([A-Za-z0-9_$]+)|(?:const|let|var)\s+([A-Za-z0-9_$]+)\s*=\s*(?:async\s*)?(?:\(|[A-Za-z0-9_$]+\s*=>))"
)
ROUTE_RE = re.compile(r"""['"](/api/[A-Za-z0-9_./:-]+)['"]""")


def code_files(root):
    folder = root / CODE_DIR
    if not folder.is_dir():
        return []
    items = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.name in SKIP_FILES:
            continue
        if set(path.relative_to(root).parts) & SKIP_PARTS:
            continue
        if path.suffix.lower() in CODE_SUFFIXES:
            items.append(path)
    return items


def overview(root, cfg):
    slug = cfg.get("slug") or ""
    files = code_files(root)
    buckets = {}
    for path in files:
        rel = path.relative_to(root).as_posix()
        dir_parts = rel.split("/")[:-1]
        group = "/".join(dir_parts[:4])
        buckets[group] = buckets.get(group, 0) + 1
    lines = [f"代码区概览（{slug}，共 {len(files)} 个代码文件）："]
    for group, count in sorted(buckets.items()):
        lines.append(f"  {group}/（{count} 个文件）")
    if not buckets:
        lines.append("  （暂无代码文件）")
    return "\n".join(lines)


def _py_symbols(rel, text, needle):
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError:
        return {}
    hits = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if needle in node.name.lower():
                end = getattr(node, "end_lineno", node.lineno) or node.lineno
                kind = "class" if isinstance(node, ast.ClassDef) else "def"
                hits[node.lineno] = f"  {rel}:{node.lineno}-{end}  {kind} {node.name}"
    return hits


def _js_symbol_end(tokens, start_line):
    """定位 JS/TS 函数或类定义对应的结束行号，方便只读片段不读整篇文件。"""
    idx = next((i for i, (_, ln) in enumerate(tokens) if ln >= start_line), len(tokens))
    while idx < len(tokens) and tokens[idx][1] == start_line:
        tok = tokens[idx][0]
        if tok == "function":
            idx = _skip_func_header(tokens, idx + 1)
            break
        if tok == "(":
            idx = _skip_func_header(tokens, idx)
            break
        if tok in ("{", ";"):
            break
        idx += 1
    while idx < len(tokens) and tokens[idx][0] not in ("{", ";"):
        if tokens[idx][0] == "(":
            idx = _skip_group(tokens, idx, "(", ")")
            continue
        idx += 1
    if idx >= len(tokens) or tokens[idx][0] != "{":
        return start_line
    end_idx = _skip_group(tokens, idx, "{", "}") - 1
    return tokens[end_idx][1] if 0 <= end_idx < len(tokens) else start_line


def _collect_file_hits(rel, text, needle, groups):
    if needle in rel.lower():
        groups["文件"].append(f"  {rel}（{len(text.splitlines())} 行）")
    if needle not in text.lower():
        return
    suffix = Path(rel).suffix.lower()
    symbols = _py_symbols(rel, text, needle) if suffix == ".py" else {}
    js_toks = _js_tokens(text, 1) if (suffix in JS_SUFFIXES or suffix == ".vue") else None
    groups["定义或接口"].extend(symbols.values())
    is_test = "/tests/" in rel or "/test_" in rel or ".test." in rel
    for no, line in enumerate(text.splitlines(), 1):
        if no in symbols or needle not in line.lower():
            continue
        match = JS_SYMBOL_RE.match(line)
        named = match and any(needle in name.lower() for name in match.groups() if name)
        if named:
            end = _js_symbol_end(js_toks, no) if js_toks else no
            span = f"{no}-{end}" if end > no else str(no)
            groups["定义或接口"].append(f"  {rel}:{span}  {line.strip()[:88]}")
        elif ROUTE_RE.search(line):
            groups["定义或接口"].append(f"  {rel}:{no}  {line.strip()[:88]}")
        else:
            groups["相关测试" if is_test else "引用线索"].append(f"  {rel}:{no}")


def search_symbols(root, query, limit=5, also=()):
    needles = tuple(dict.fromkeys(q.strip().lower() for q in (query, *also) if q.strip()))
    groups = {key: [] for key in ("项目记录", "在途任务单", "定义或接口", "引用线索", "相关测试", "文件")}
    for path in sorted((root / MEMORY).glob("0[0-35]-*.md")):
        for no, line in enumerate(path.read_text("utf8").splitlines(), 1):
            if any(n in line.lower() for n in needles):
                groups["项目记录"].append(f"  {path.name}:{no}  {line.strip()[:88]}")
    for card in active_cards(root):
        content = card.path.read_text("utf8", errors="replace").lower()
        if any(n in content for n in needles):
            groups["在途任务单"].append(f"  {ACTIVE_DIR}/{card.path.name}（{card.status}｜{card.title}）")
    for path in code_files(root):
        rel = path.relative_to(root).as_posix()
        content = path.read_text("utf8", errors="replace")
        for needle in needles:
            _collect_file_hits(rel, content, needle, groups)
    merged = []
    for title, hits in groups.items():
        hits = list(dict.fromkeys(hits))
        if hits:
            more = f"（另有 {len(hits) - limit} 处，可加 --limit 或单独查关键词）" if len(hits) > limit else ""
            merged.extend([title + more, *hits[:limit]])
    return "\n".join(merged) if merged else f"未找到与“{query}”相关的记录或代码"


def main(argv=None):
    parser = argparse.ArgumentParser(description="V8.0 代码与符号精准定位")
    parser.add_argument("query", nargs="?", default="", help="模块名、函数名、类名或接口路径关键词")
    parser.add_argument("--limit", type=int, default=5, help="每类最多显示条数")
    parser.add_argument("--also", action="append", default=[], help="追加检索词，可重复使用；合并去重")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 100 or len(args.also) > 4:
        parser.error("--limit 须为 1～100，--also 最多四次")
    try:
        root = find_root()
        cfg = load_config(root)
    except ProjectNotFound as exc:
        print(exc)
        return 2
    if not args.query.strip():
        print(overview(root, cfg))
        return 0
    print(search_symbols(root, args.query, args.limit, args.also))
    return 0


if __name__ == "__main__":
    sys.exit(main())
