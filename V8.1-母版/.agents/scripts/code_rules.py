"""多语言代码深层规范检查：Python 语法/嵌套/裸吞异常，JS/TS/Vue 控制流嵌套深度。"""

import ast
import re

JS_SUFFIXES = {".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx"}
SCRIPT_TAG_RE = re.compile(r"<script\b[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)
TOKEN_RE = re.compile(
    r"//[^\n]*|/\*[\s\S]*?\*/|'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`"
    r"|=>|\b(?:if|else|for|while|switch|try|catch|finally|function|return|throw|break|continue|const|let|var)\b|[(){};=:|&]"
)
SINGLE_STMT_STOP = {";", "=", "return", "throw", "break", "continue", "const", "let", "var"}
CONTROL = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.TryStar, ast.Match,
           ast.With, ast.AsyncWith)
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _depth_walk(node, depth):
    base = 0 if isinstance(node, FUNCTIONS) else depth
    if isinstance(node, CONTROL):
        base += 1
    best = (base, getattr(node, "lineno", 1))
    for child in ast.iter_child_nodes(node):
        step = base
        is_elif = (isinstance(node, ast.If) and isinstance(child, ast.If)
                   and child in node.orelse and child.col_offset == node.col_offset)
        if is_elif:
            step -= 1
        sub = _depth_walk(child, step)
        if sub[0] > best[0]:
            best = sub
    return best


def python_depth(tree):
    """返回 (最大嵌套层数, 行号)。函数和类内部重新计数，elif 不加深。"""
    return _depth_walk(tree, 0)


def _bare_except_pass_lines(tree):
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler) or node.type is not None:
            continue
        body = [stmt for stmt in node.body if not (
            isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
        )]
        if len(body) == 1 and isinstance(body[0], ast.Pass):
            lines.append(node.lineno)
    return sorted(lines)


def silent_except_warnings(rel, tree):
    """捕获具体异常但直接 pass 未做任何处理时发出代码风格提醒。"""
    warnings = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler) or node.type is None:
            continue
        body = [stmt for stmt in node.body if not (
            isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
        )]
        if len(body) == 1 and isinstance(body[0], ast.Pass):
            warnings.append(("代码风格", f"{rel}:{node.lineno}", "捕获异常后直接 pass 容易吞掉错误，请显式处理或注释原因"))
    return warnings


def _line_at(text, offset):
    return text.count("\n", 0, offset) + 1


def _js_tokens(text, base_line=1):
    tokens = []
    for match in TOKEN_RE.finditer(text):
        raw = match.group(0)
        first = raw[0]
        if first in ("'", '"', "`") or raw.startswith(("//", "/*")):
            continue
        tokens.append((raw, base_line + _line_at(text, match.start()) - 1))
    return tokens


def _skip_group(tokens, idx, open_tok, close_tok):
    if idx >= len(tokens) or tokens[idx][0] != open_tok:
        return idx
    depth = 0
    while idx < len(tokens):
        tok = tokens[idx][0]
        if tok == open_tok:
            depth += 1
        elif tok == close_tok:
            depth -= 1
            if depth == 0:
                return idx + 1
        idx += 1
    return idx


def _skip_func_header(tokens, idx):
    """跳过函数泛型约束、参数解构及 TS 返回类型注解，直达函数体左大括号。"""
    while idx < len(tokens) and tokens[idx][0] == "{":
        idx = _skip_group(tokens, idx, "{", "}")
    idx = _skip_group(tokens, idx, "(", ")")
    if idx >= len(tokens) or tokens[idx][0] != ":":
        return idx
    idx += 1
    while idx < len(tokens):
        tok = tokens[idx][0]
        if tok == "(":
            idx = _skip_group(tokens, idx, "(", ")")
        elif tok == "=>":
            idx += 1
        elif tok == "{":
            idx = _skip_group(tokens, idx, "{", "}")
            if idx < len(tokens) and tokens[idx][0] in ("|", "&"):
                idx += 1
                continue
            break
        else:
            break
    return idx


def _open_brace(stack, depth, best, pending, line):
    kind, kline = pending or ("plain", line)
    if kind == "func":
        stack.append(("func", depth))
        return 0, best
    if kind == "control":
        depth += 1
        stack.append(("control", 1))
        return depth, (depth, kline) if depth > best[0] else best
    stack.append(("plain", 0))
    return depth, best


def _close_brace(stack, depth):
    if not stack:
        return depth
    kind, saved = stack.pop()
    return saved if kind == "func" else max(0, depth - saved)


def _js_block_depth(tokens):
    """按大括号栈统计 JS/TS 控制流嵌套层数；函数/箭头回调归零重算，else if 同层不累加。"""
    stack, depth, best, pending, idx = [], 0, (0, 1), None, 0
    while idx < len(tokens):
        tok, line = tokens[idx]
        if tok in ("if", "for", "while", "switch", "catch"):
            idx = _skip_group(tokens, idx + 1, "(", ")")
            pending = ("control", line)
            continue
        if tok == "else" and idx + 1 < len(tokens) and tokens[idx + 1][0] == "if":
            idx += 1
            continue
        if tok in ("else", "try", "finally"):
            pending = ("control", line)
        elif tok == "function":
            idx = _skip_func_header(tokens, idx + 1)
            pending = ("func", line)
            continue
        elif tok == "=>":
            pending = ("func", line) if idx + 1 < len(tokens) and tokens[idx + 1][0] == "{" else None
        elif tok == "{":
            depth, best = _open_brace(stack, depth, best, pending, line)
            pending = None
        elif tok == "}":
            depth, pending = _close_brace(stack, depth), None
        elif tok in SINGLE_STMT_STOP:
            pending = None
        idx += 1
    return best


def js_depth(text, suffix):
    """返回 JS/TS 或 Vue <script> 的 (最大控制流嵌套层数, 行号)。"""
    if suffix == ".vue":
        best = (0, 1)
        for match in SCRIPT_TAG_RE.finditer(text):
            start_line = _line_at(text, match.start(1))
            sub = _js_block_depth(_js_tokens(match.group(1), start_line))
            if sub[0] > best[0]:
                best = sub
        return best
    return _js_block_depth(_js_tokens(text, 1))


def file_nesting_depth(suffix, text):
    if suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return None
        return python_depth(tree)
    if suffix in JS_SUFFIXES or suffix == ".vue":
        return js_depth(text, suffix)
    return None


def code_deep_problems(rel, suffix, text, max_nesting, legacy_depth=0):
    problems = []
    if suffix == ".py":
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            return [("语法", f"{rel}:{exc.lineno}", f"Python 语法错误：{exc.msg}")]
        for lineno in _bare_except_pass_lines(tree):
            problems.append(("异常处理", f"{rel}:{lineno}", "禁止裸 except: pass 静默吞掉所有异常"))
        depth, line = python_depth(tree)
    elif suffix in JS_SUFFIXES or suffix == ".vue":
        depth, line = js_depth(text, suffix)
    else:
        return []
    if depth <= max_nesting or (legacy_depth and depth <= legacy_depth):
        return problems
    if legacy_depth:
        problems.append(("嵌套", f"{rel}:{line}", f"嵌套 {depth} 层，超过登记的历史上限 {legacy_depth}（只减不增）"))
    else:
        problems.append(("嵌套", f"{rel}:{line}", f"嵌套 {depth} 层，最多 {max_nesting} 层"))
    return problems
