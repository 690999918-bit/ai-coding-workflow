"""轻量记忆体检：确定性重复、显式规则键冲突。默认只读；不猜测语义。"""
import argparse
import re
import os
import tempfile
from collections import defaultdict
from pathlib import Path

from common import MEMORY, find_root, start_hint

NAMES = ("01-项目底线与避坑记录.md", "02-当前有效业务规则.md", "03-已取消与禁止恢复.md")
KEY = re.compile(r'^\[([a-z][a-z0-9_.-]*)\]\s*(.*?)\s*$')

def entries(text):
    fence = None
    section = 0
    for i, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        marker = re.match(r'^(`{3,}|~{3,})', stripped)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            continue
        if not fence and re.match(r"^#{1,6}\s", line):
            section = i
        if fence or not line.startswith('- '):
            continue
        body = line[2:].strip()
        if not body or body.startswith(('已失效', '（暂无', '暂无', '（待填', '待填')):
            continue
        yield i, body, section


def _scan_file_entries(rel, raw, index, groups, subjects):
    """扫描单份记忆文件：提取完全重复行，并按显式键或主题归组。"""
    issues, seen, duplicate = [], {}, set()
    text = raw.decode("utf-8")
    source_lines = text.splitlines()
    for number, body, section in entries(text):
        where = f'{rel}:{number}'
        # 同文件完全相同的独立单行条目才可自动去重，保留来源和第一条。
        if body in seen:
            first_where, first_line, first_section = seen[body]
            issues.append(('规则体检', where, f'与 {first_where} 重复'))
            if source_lines[number - 1] == first_line and section == first_section:
                duplicate.add(number)
            continue
        seen[body] = (where, source_lines[number - 1], section)
        subject = body.split(' · ', 1)[0].strip()
        match = KEY.fullmatch(subject)
        if match and match.group(2):
            groups[match.group(1)].append((index, match.group(2), where))
        elif not match:
            subjects[subject].append((index, where))
    return issues, duplicate


def _safe_dedup_bytes(raw, duplicate):
    """有缩进续行的条目不可自动删除，避免破坏 Markdown 结构。"""
    lines = raw.decode('utf8').splitlines(keepends=True)
    safe = set()
    for n in duplicate:
        following = next((line for line in lines[n:] if line.strip()), "")
        if not following.startswith((" ", "\t")):
            safe.add(n)
    if not safe:
        return None
    return ''.join(l for i, l in enumerate(lines, 1) if i not in safe).encode('utf8')


def inspect(root, read=None):
    issues, removals, groups, subjects = [], {}, defaultdict(list), defaultdict(list)
    for index, name in enumerate(NAMES):
        rel = f'{MEMORY}/{name}'
        path = root / rel
        if read is None and (path.is_symlink() or path.parent.is_symlink() or path.is_junction() or path.parent.is_junction()):
            issues.append(('记忆体检', rel, '记忆文件或目录是链接，不读取或修改'))
            continue
        raw = read(rel) if read is not None else path.read_bytes() if path.is_file() else None
        if raw is None:
            continue
        file_issues, duplicate = _scan_file_entries(rel, raw, index, groups, subjects)
        issues.extend(file_issues)
        cleaned = _safe_dedup_bytes(raw, duplicate) if duplicate else None
        if cleaned is not None:
            removals[path] = (raw, cleaned)
    for key, records in groups.items():
        active = [(value, where) for i, value, where in records if i != 2]
        banned = [where for i, _, where in records if i == 2]
        if active and banned:
            issues.append(('记忆冲突', active[0][1], f'规则键 {key} 同时有效和禁止恢复：{banned[0]}，负责人核实'))
        if len(active) > 1 and len({v for v, _ in active}) == 1:
            issues.append(('规则体检', active[1][1], f'规则键 {key} 重复登记，核对来源后合并'))
        if len({v for v, _ in active}) > 1:
            issues.append(('记忆冲突', active[0][1], f'规则键 {key} 存在不同有效值：' + '、'.join(w for _, w in active[1:]) + '，负责人核实'))
    for subject, records in subjects.items():
        active = [where for i, where in records if i != 2]
        banned = [where for i, where in records if i == 2]
        if active and banned:
            issues.append(('记忆冲突', active[0], f'同名条目同时有效和禁止恢复：{banned[0]}，负责人核实'))
        elif len(active) > 1:
            issues.append(('规则体检', active[1], f'与 {active[0]} 主题重复，核对来源后合并'))
    issues.extend(field_conflicts(root, read))
    return issues, removals


def field_conflicts(root, read=None):
    """字段表：同一英文名不同定义，或同一中文名映射不同英文名。"""
    rel = f'{MEMORY}/05-公共字段库.md'
    path = root / rel
    if read is None and (path.is_symlink() or path.parent.is_symlink() or path.is_junction() or path.parent.is_junction()):
        return [('记忆体检', rel, '字段库路径是链接，不读取')]
    raw = read(rel) if read is not None else path.read_bytes() if path.is_file() else None
    if raw is None:
        return []
    issues, names, definitions = [], {}, {}
    for number, line in enumerate(raw.decode('utf8').splitlines(), 1):
        if not line.startswith('|') or not line.rstrip().endswith('|'):
            continue
        cells = [part.strip().strip('`') for part in line.strip().strip('|').split('|')]
        if len(cells) != 7 or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', cells[1]):
            continue
        cn, en = cells[:2]
        where = f'{rel}:{number}'
        signature = tuple(cells[2:5])
        if en in definitions and definitions[en][0] != signature:
            issues.append(('记忆冲突', where, f'字段 {en} 定义不同：{definitions[en][1]}，负责人核实'))
        if cn in names and names[cn][0] != en:
            issues.append(('记忆冲突', where, f'同一中文字段对应不同英文名：{names[cn][1]}，负责人核实'))
        definitions.setdefault(en, (signature, where))
        names.setdefault(cn, (en, where))
    return issues


def atomic_replace(path, before, after):
    if path.read_bytes() != before or path.is_symlink():
        raise OSError(f'文件已变，停止：{path}')
    fd, name = tempfile.mkstemp(prefix='.memory-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(after)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, path.stat().st_mode & 0o777)
        if path.read_bytes() != before or path.is_symlink():
            raise OSError(f'文件已变，停止：{path}')
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='仅删除同文件完全相同的独立单行重复项；需负责人授权')
    args = parser.parse_args()
    root = find_root()
    if args.apply:
        hint = start_hint(root)
        if hint:
            parser.error(hint)
    issues, removals = inspect(root)
    if args.apply:
        if any(category == '记忆冲突' for category, _, _ in issues):
            print('存在冲突，保持原文，先由负责人核实')
        else:
            for path, (before, after) in removals.items():
                atomic_replace(path, before, after)
                print(f'已去重：{path.name}')
            issues, _ = inspect(root)
    for category, where, message in issues:
        print(f'[{category}] {where}：{message}')
    print(f'记忆体检：{len(issues)} 项问题；默认不改写或自动裁决冲突')
    return int(bool(issues))

if __name__ == '__main__':
    raise SystemExit(main())
