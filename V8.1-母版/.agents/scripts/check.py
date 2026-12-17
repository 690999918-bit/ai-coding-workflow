"""V8.0 统一检查命令。

用法（项目根目录）：
  python -B -X utf8 .agents/scripts/check.py            全量检查
  python -B -X utf8 .agents/scripts/check.py --staged   只查暂存（提交钩子用）
  python -B -X utf8 .agents/scripts/check.py --message  校验提交说明
  python -B -X utf8 .agents/scripts/check.py --quick    同时跑项目小卡的快查命令
  python -B -X utf8 .agents/scripts/check.py --baseline 扫描并写入/收紧老项目历史超标基线（只减不增）
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cache import clear_cache, same_as_passed, save_pass
from checks import (all_targets, build_baseline, card_problems_all, doc_problems,
                    rule_health_problems)
from common import MARKER, ProjectNotFound, find_root, load_config, start_hint, git_bin
from health import all_warnings, configuration_warnings
from secret_scan import outside_problems, outside_targets, scan_text
from staging import (commit_card_problems, export_index, file_checks, index_changes, merge_in_progress,
                     mount_snapshot_deps, protected_problems, staged_checks, unmount_snapshot_deps)
from task_card import card_paths, duplicate_problems, find_card
from delivery import material, staged_gate

MESSAGE_RE = re.compile(r"^(feat|fix|refactor|docs|test|chore|style|perf|build|ci|revert): "
                        r"\[(\d{8}-\d{2})\] \S.*[\u4e00-\u9fff]")


def merge_problems(root, cfg, text):
    """合并提交：未涉及受保护路径时跳过说明格式校验；涉及时仍核对受保护复审门禁。"""
    if not cfg.get("protected_paths"):
        return []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    found = MESSAGE_RE.match(lines[0] if lines else "")
    key = found.group(2) if found else None
    try:
        return protected_problems(root, cfg, index_changes(root), key)
    except ValueError as exc:
        return [("环境", "Git", str(exc))]


def message_problems(root, cfg, text):
    lines = [line.strip() for line in text.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    first = lines[0] if lines else ""
    found = MESSAGE_RE.match(first)
    if not found:
        return [("提交说明", "第 1 行", "格式应为 类型: [编号] 中文说明，如 fix: [20261215-01] 修复导出失败")]
    key = found.group(2)
    card = find_card(root, key)
    if card is None:
        return [("提交说明", "第 1 行", f"找不到编号对应的任务单：{key}")]
    if not (root / ".git").exists():
        return []
    try:
        changes = index_changes(root)
        return staged_gate(root, cfg, changes, key) or commit_card_problems(root, card, changes) or protected_problems(root, cfg, changes, key)
    except ValueError as exc:
        return [("环境", "Git", str(exc))]


def run_quick(root, command, isolated=False, receipt=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    try:
        if isolated:
            from sandbox import linux_command
            import shutil
            backend = shutil.which("bwrap") if sys.platform.startswith("linux") else None
            if not backend:
                return 1, "隔离快查不可用：需要 Linux bubblewrap；未执行快查命令"
            result = subprocess.run(linux_command(root, ["sh", "-c", command], backend),
                                    env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=180, check=False)
        else:
            result = subprocess.run(command, cwd=root, shell=True, capture_output=True,
                                    timeout=180, check=False, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, f"快查命令没跑起来：{exc}"
    raw = result.stdout + result.stderr
    output = raw.decode("utf-8", errors="replace").strip()
    if receipt is not None:
        receipt.update(exit_code=result.returncode, sha256=hashlib.sha256(raw).hexdigest())
        counts = re.findall(r"(?:Ran \d+ tests? in [0-9.]+s|\b\d+ (?:passed|failed|skipped|errors?|xfailed|xpassed)\b)", output)
        receipt["summary"] = "；".join(dict.fromkeys(counts[-8:]))
    return result.returncode, "\n".join(output.splitlines()[-12:])


def _run_staged_quick(root, cfg, command, receipt):
    with TemporaryDirectory() as folder:
        snapshot = Path(folder).resolve()
        export_index(root, snapshot)
        links = mount_snapshot_deps(root, snapshot, cfg)
        try:
            return run_quick(snapshot, command, cfg.get("isolate_check", False), receipt=receipt)
        finally:
            unmount_snapshot_deps(links)


def check_quick(root, cfg, staged, receipt=None):
    command = cfg["check_cmd"].strip()
    if not command:
        return []
    try:
        if staged:
            code, tail = _run_staged_quick(root, cfg, command, receipt)
        else:
            code, tail = run_quick(root, command, cfg.get("isolate_check", False), receipt=receipt)
    except (OSError, ValueError) as exc:
        return [("快查", "项目快查未通过", str(exc))]
    if code:
        return [("快查", "项目快查未通过", tail[-1500:] or f"退出码 {code}")]
    print("项目快查通过" + ("（暂存快照）" if staged else "（工作区）"))
    return []


def report(problems, ok_text):
    if not problems:
        print(f"检查通过（{ok_text}）：0 问题")
        return 0
    for category, where, message in problems:
        print(f"- [{category}] {where}：{message}")
    print(f"未通过：{len(problems)} 个问题")
    return 1


def save_baseline(root, cfg):
    baseline = build_baseline(root, cfg)
    card_path = root / MARKER
    raw = json.loads(card_path.read_text(encoding="utf-8"))
    previous = raw.get("grandfathered") or {}
    if previous or raw.get("baseline_initialized"):
        for rel, limits in baseline.items():
            old = previous.get(rel, {})
            if any(value > old.get(name, 0) for name, value in limits.items()):
                print(f"历史上限只能收紧，不能扩大或新增豁免：{rel}，原记录未改")
                return 1
    raw["baseline_initialized"] = True
    raw["grandfathered"] = baseline
    card_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    clear_cache(root)
    print(f"已更新历史超标基线（只减不增）：共 {len(baseline)} 个文件写入 {MARKER.as_posix()}")
    for rel, info in baseline.items():
        parts = [f"行数≤{info['max_lines']}" if "max_lines" in info else "",
                 f"嵌套≤{info['max_nesting']}" if "max_nesting" in info else ""]
        print(f"  {rel}（{'，'.join(p for p in parts if p)}）")
    return 0


def _collect_problems(root, cfg, args, candidate=None):
    has_material = True
    if args.staged:
        try:
            changes = index_changes(root)
            has_material = bool(material(changes))
            reuse = not args.quick and not cfg.get("check_cmd") and same_as_passed(root)
            gate = staged_gate(root, cfg, changes)
            cached, problems = staged_checks(root, cfg, changes, reuse and not gate)
            problems += gate
        except ValueError as exc:
            return None, [("环境", "Git", str(exc))], True
        if cached:
            return "cached", [], has_material
    else:
        problems = (file_checks(root, cfg, all_targets(root))
                    + outside_problems(root, cfg, outside_targets(root)))
        if candidate:
            problems += scan_text(candidate.path.relative_to(root).as_posix(), candidate.render(), cfg)
        elif (root / ".git").exists():
            problems += protected_problems(root, cfg)
    problems += duplicate_problems(card_paths(root))
    problems += doc_problems(root, cfg) + card_problems_all(root, candidate)
    if args.staged:
        try:
            # 从 Git index 读取实际提交的记忆，不用未暂存文件替代。
            names = set(subprocess.run([git_bin(), "ls-files", "-z"], cwd=root, capture_output=True, check=True, timeout=30).stdout.decode("utf8").split("\0"))
            def read_index(rel):
                if rel not in names:
                    return None
                return subprocess.run([git_bin(), "show", ":" + rel], cwd=root, capture_output=True, check=True, timeout=30).stdout
            problems += rule_health_problems(root, read_index)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            problems.append(("记忆体检", "Git 暂存区", f"无法读取暂存记忆：{exc}"))
    else:
        problems += rule_health_problems(root)
    return "checked", problems, has_material


def check_candidate(root, cfg, card, receipt=None):
    """送审前检查待保存的任务单，只有正式全量检查才写缓存。"""
    args = argparse.Namespace(staged=False, quick=False)
    _, problems, _ = _collect_problems(root, cfg, args, card)
    return _finish_report(root, cfg, args, problems, save_cache=False, receipt=receipt)


def _finish_report(root, cfg, args, problems, save_cache=True, receipt=None, skip_quick=False):
    warnings = configuration_warnings(root, cfg) + all_warnings(root, cfg)
    if not problems and not skip_quick:
        problems += check_quick(root, cfg, args.staged or not save_cache, receipt=receipt)
    for category, where, message in problems:
        print(f"- [{category}] {where}：{message}")
    if warnings:
        limit = 5 if (args.staged or not save_cache) else len(warnings)
        for category, where, message in warnings[:limit]:
            print(f"- [{category}] {where}：{message}")
        if len(warnings) > limit:
            print(f"另有 {len(warnings) - limit} 条提醒，按需用 check.py 查看全部")
    if problems:
        print(f"未通过：{len(problems)} 个问题")
        if not args.staged:
            clear_cache(root)
        return 1
    label = "底座检查通过" if (not cfg["check_cmd"].strip() or skip_quick) else "检查通过"
    print(f"{label}：0 问题，{len(warnings)} 条提醒")
    if not args.staged and save_cache:
        save_pass(root)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="V8.0 统一检查")
    parser.add_argument("--staged", action="store_true", help="只查本次暂存文件")
    parser.add_argument("--message", metavar="文件", help="校验提交说明文件")
    parser.add_argument("--quick", action="store_true", help="同时跑项目小卡的快查命令")
    parser.add_argument("--baseline", action="store_true", help="扫描并更新老项目历史超标豁免基线")
    parser.add_argument("--root", help="项目根目录（默认自动向上查找）")
    args = parser.parse_args(argv)
    try:
        root = Path(args.root).resolve() if args.root else find_root()
        if (root / ".agents/upgrade-transaction.json").exists():
            print("升级事务未完成，请先 recover，停止检查与提交")
            return 2
        cfg = load_config(root)
    except ProjectNotFound as exc:
        print(exc)
        return 2
    if args.baseline:
        hint = start_hint(root)
        if hint:
            print(hint)
            return 1
        return save_baseline(root, cfg)
    if args.message:
        duplicates = duplicate_problems(card_paths(root))
        if duplicates:
            return report(duplicates, "任务单")
        text = Path(args.message).read_text(encoding="utf-8", errors="replace")
        try:
            merging = merge_in_progress(root)
        except ValueError as exc:
            return report([("环境", "Git", str(exc))], "提交说明")
        if merging:
            args.staged = True
            _, probs, has_mat = _collect_problems(root, cfg, args)
            if not probs:
                probs = merge_problems(root, cfg, text)
            if not probs and has_mat:
                probs = check_quick(root, cfg, True)
            if not probs:
                print("正在合并：跳过提交说明格式检查")
                return 0
            return report(probs, "合并提交")
        return report(message_problems(root, cfg, text), "提交说明")
    state, problems, has_material = _collect_problems(root, cfg, args)
    if state is None:
        return report(problems, "暂存检查")
    if state == "cached":
        for category, where, message in configuration_warnings(root, cfg):
            print(f"- [{category}] {where}：{message}")
        print("底座检查通过（沿用上次全量检查结果，文件未变）：0 问题")
        return 0
    skip_quick = args.staged and not args.quick and not has_material
    return _finish_report(root, cfg, args, problems, skip_quick=skip_quick)


if __name__ == "__main__":
    sys.exit(main())
