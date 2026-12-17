"""任务单读写：固定四块——目标与验收、范围和限制、进度和证据、下一步。"""

import os
import re
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from common import ACTIVE_DIR, ARCHIVE_DIR, git_bin

SECTIONS = ("目标与验收", "范围和限制", "进度和证据", "下一步")
STATUSES = ("开发中", "待审核", "待验收", "已归档", "已暂停", "待批准")
RISKS = ("低", "中", "高")
WEAK_EVIDENCE = {"ok", "pass", "done", "yes", "1", "-", "无", "略", "好",
                 "通过", "完成", "已完成", "已测", "已测试", "正常", "无误", "没问题", "待补", "同上"}
ITEM_RE = re.compile(r"^- \[([ xX])\] (.*?)(?:　证据[：:](.*))?$")
HEAD_RE = re.compile(r"^## (.+?)\s*$")
META_RE = re.compile(r"^- ([^：]+)：(.*)$")
KEY_RE = re.compile(r"^任务单-(\d{8}-\d{2})(?:-.+)?$")


def extract_key(stem):
    found = KEY_RE.match(stem)
    return found.group(1) if found else stem.removeprefix("任务单-")


def safe_card_topic(title):
    """清洗任务主题用于文件名，保留中文、字母、数字与连字符，方便在文件夹直接看清改了什么。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t\s]+', "-", (title or "").strip())
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-._")
    return cleaned[:32].rstrip("-._")


def now_text():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _trim_section(rows):
    start = 0
    end = len(rows)
    while start < end and not rows[start].strip():
        start += 1
    while end > start and not rows[end - 1].strip():
        end -= 1
    return list(rows[start:end])


def parse(text):
    meta, sections, current = {}, {}, None
    for line in text.splitlines():
        head = HEAD_RE.match(line)
        if head:
            current = head.group(1).strip()
            sections.setdefault(current, [])
            continue
        if current is None:
            found = META_RE.match(line)
            if found:
                meta[found.group(1).strip()] = found.group(2).strip()
            continue
        sections[current].append(line)
    return meta, {name: _trim_section(rows) for name, rows in sections.items()}


class Card:
    def __init__(self, path, text=None):
        self.path = Path(path)
        self.key = extract_key(self.path.stem)
        raw = text if text is not None else self.path.read_text(encoding="utf-8")
        self.meta, self.sections = parse(raw)

    @property
    def status(self):
        return self.meta.get("状态", "")

    @property
    def title(self):
        return self.meta.get("主题", "")

    def set_meta(self, key, value):
        self.meta[key] = value

    def acceptance(self):
        items = []
        for line in self.sections.get("目标与验收", []):
            found = ITEM_RE.match(line.strip())
            if found:
                items.append({
                    "checked": found.group(1).lower() == "x",
                    "text": found.group(2).strip(),
                    "evidence": (found.group(3) or "").strip(),
                })
        return items

    def next_step(self):
        rows = [line[2:].strip() for line in self.sections.get("下一步", []) if line.startswith("- ")]
        return rows[0] if rows else ""

    def set_next(self, text):
        self.sections["下一步"] = [f"- {text}"]

    def add_progress(self, text, stamp=None):
        rows = [line for line in self.sections.get("进度和证据", []) if line.strip()]
        rows.append(f"- {stamp or now_text()} {text}")
        self.sections["进度和证据"] = rows

    def mark_evidence(self, index, evidence):
        lines = self.sections.get("目标与验收", [])
        seen = 0
        for pos, line in enumerate(lines):
            found = ITEM_RE.match(line.strip())
            if not found:
                continue
            seen += 1
            if seen == index:
                lines[pos] = f"- [x] {found.group(2).strip()}　证据：{evidence}"
                return True
        return False

    def render(self):
        lines = [f"# 任务单-{self.key}", ""]
        for key, value in self.meta.items():
            lines.append(f"- {key}：{value}")
        for name in SECTIONS:
            lines += ["", f"## {name}", *_trim_section(self.sections.get(name, []))]
        for name, body in self.sections.items():
            cleaned = _trim_section(body)
            if name not in SECTIONS and cleaned:
                lines += ["", f"## {name}", *cleaned]
        return "\n".join(lines).rstrip() + "\n"

    def save(self):
        with tempfile.TemporaryDirectory(dir=self.path.parent) as folder:
            tmp = Path(folder) / self.path.name
            tmp.write_text(self.render(), encoding="utf-8", newline="\n")
            os.replace(tmp, self.path)


def cards_in(folder):
    if not folder.is_dir():
        return []
    return sorted((Card(path) for path in folder.glob("任务单-*.md")), key=lambda c: c.key)


def active_cards(root):
    return cards_in(Path(root) / ACTIVE_DIR)


class CardNumberError(ValueError):
    """编号不唯一或不能安全分配时停止操作。"""


def card_paths(root):
    for folder in (ACTIVE_DIR, ARCHIVE_DIR):
        yield from (Path(root) / folder).glob("任务单-*.md")


def duplicate_problems(paths):
    seen, issues = {}, []
    for path in paths:
        key = extract_key(path.stem)
        if key in seen:
            issues.append(("任务单", key, f"编号重复：{seen[key]} 和 {path}，请核对来源并重新编号"))
        seen[key] = path
    return issues


def find_card(root, key):
    clean = str(key or "").strip().removeprefix("任务单-")
    matches = [p for p in card_paths(root) if extract_key(p.stem) == clean]
    if len(matches) > 1:
        raise CardNumberError(duplicate_problems(matches)[0][2])
    return Card(matches[0]) if matches else None


def next_key(root, day=None):
    day = day or datetime.now().strftime("%Y%m%d")
    keys = [extract_key(p.stem) for p in card_paths(root)]
    nums = [int(k.rsplit("-", 1)[-1]) for k in keys if k.startswith(f"{day}-") and k.rsplit("-", 1)[-1].isdigit()]
    start = max(nums, default=0) + 1
    if (root / ".git").exists():
        raw = subprocess.run([git_bin(), "rev-parse", "--git-common-dir"], cwd=root,
                             capture_output=True, timeout=10, check=False)
        if raw.returncode or not raw.stdout.strip():
            raise CardNumberError("无法确定 Git 共享目录，未分配任务编号")
        # 同一仓库的分支和工作树共享占号记录，切分支后不可重复使用。
        shared = root / raw.stdout.decode("utf8").strip()
        old_slots = shared / f"v{7}-task-ids"
        new_slots = shared / "v8-task-ids"
        if old_slots.exists() and new_slots.exists():
            raise CardNumberError("发现两套任务占号目录，先核对合并编号记录，未分配任务编号")
        slots = (old_slots if old_slots.exists() else new_slots) / day
        slots.mkdir(parents=True, exist_ok=True)
        for number in range(start, 100):
            try:
                (slots / str(number)).mkdir()
            except FileExistsError:
                continue
            return f"{day}-{number:02d}"
    elif start <= 99:
        return f"{day}-{start:02d}"
    raise CardNumberError("当日两位任务编号已用尽，未创建任务单")


def _claim_card_file(root, folder, key, suffix, text):
    lock = folder / f".lock-{key}"
    try:
        lock.mkdir()
    except FileExistsError:
        return None
    try:
        if find_card(root, key) is not None:
            return None
        filename = f"任务单-{key}-{suffix}.md" if suffix else f"任务单-{key}.md"
        card = Card(folder / filename, text)
        with card.path.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(card.render())
        return card
    except FileExistsError:
        return None
    finally:
        lock.rmdir()


def new_card(root, title, goals=(), risk="低"):
    folder = Path(root) / ACTIVE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    items = [f"- [ ] {goal}　证据：" for goal in goals if goal.strip()]
    if not items:
        items = ["- [ ] （写一条能验证的验收项）　证据："]
    suffix = safe_card_topic(title)
    for _ in range(25):
        key = next_key(root)
        text = "\n".join([
            f"# 任务单-{key}", "",
            "- 状态：开发中",
            f"- 主题：{title.strip()}",
            f"- 风险：{risk if risk in RISKS else '低'}",
            "- 复审：",
            "- 分支：未建", "",
            "## 目标与验收", *items, "",
            "## 范围和限制", f"- 只做：{title.strip()}", "- 禁改：未授权的文件、表结构、线上配置", "",
            "## 进度和证据", f"- {now_text()} 建单", "",
            "## 下一步", "- 先查影响范围，再动手",
        ])
        card = _claim_card_file(root, folder, key, suffix, text)
        if card is not None:
            return card
        time.sleep(0.01)
    raise FileExistsError("任务编号被并发占用，核对 pending 后再建单")


def card_problems(card, require_evidence=False):
    issues = []
    if card.status not in STATUSES:
        issues.append(f"状态“{card.status or '空'}”不认识")
    risk = card.meta.get("风险", "低")
    if risk not in RISKS:
        issues.append(f"风险“{risk}”不认识，应为：低、中、高")
    review = card.meta.get("复审", "").strip()
    if card.status in ("待验收", "已归档") and risk in ("中", "高") and not review.startswith("通过"):
        issues.append(f"风险为{risk}：要先独立复审通过并用 ledger.py review 记下结论，才能待验收")
    for name in SECTIONS:
        if name not in card.sections:
            issues.append(f"缺“{name}”区块")
    items = card.acceptance()
    if not items:
        issues.append("“目标与验收”没有可打勾的验收项")
    if not card.next_step():
        issues.append("“下一步”为空")
    scope = [line.strip() for line in card.sections.get("范围和限制", []) if line.strip().startswith("- ")]
    verifying = require_evidence or card.status in ("待验收", "已归档")
    if verifying and (not scope or any("（待补）" in line for line in scope)):
        issues.append("“范围和限制”还是占位：写清只做和禁改再交验收")
    if verifying:
        for pos, item in enumerate(items, 1):
            ev = item["evidence"].strip(" 。，、,.!！;；")
            if not item["text"] or item["text"] == "（写一条能验证的验收项）":
                issues.append(f"第 {pos} 条验收目标还是占位，先写明实际目标")
            if not item["checked"]:
                issues.append(f"第 {pos} 条验收未勾选：{item['text']}")
            elif not ev:
                issues.append(f"第 {pos} 条验收缺证据：{item['text']}")
            elif len(ev) < 3 or ev.lower() in WEAK_EVIDENCE:
                issues.append(f"第 {pos} 条验收证据太敷衍（“{item['evidence']}”），请写清验证方式与实际结果")
    return issues
