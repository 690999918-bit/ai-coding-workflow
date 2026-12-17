"""统一敏感路径识别和 Git 工作区提示；交付强制等级由 delivery.minimum_risk 执行。"""

import re
import subprocess

from common import git_bin

HIGH_TOKENS = ("pay", "payment", "billing", "wallet", "refund", "auth", "login", "password",
               "secret", "permission", "role", "migrate", "migration", "schema", "deploy",
               "release", "delete", "drop", "privacy", "account", "token", "config")
SENSITIVE = re.compile(r"(?:auth|login|password|permission|payment|billing|wallet|refund|secret|privacy|migration|schema|deploy|release|token|权限|密码|支付|资金|隐私|数据库|上线|迁移)", re.I)

def sensitive_path(name):
    segments = set(re.split(r"[^a-z0-9]+", name.lower()))
    return bool(SENSITIVE.search(name) or segments.intersection(HIGH_TOKENS))


def changed_files(root):
    """git 工作区改动（含未跟踪），不是 git 仓库取不到时返回 None。"""
    try:
        result = subprocess.run(
            [git_bin(), "status", "--porcelain", "-z", "--no-renames", "-uall"],
            cwd=root, capture_output=True, timeout=15, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    names = {row[3:] for row in result.stdout.decode("utf-8", errors="replace").split("\0") if len(row) >= 4}
    return sorted(names)


def path_hits(files):
    """代码区改动路径里命中敏感词的清单（按词段比对，避免 display 撞 pay 这类误报）。"""
    hits = []
    for rel in files or []:
        if sensitive_path(rel):
            hits.append(rel)
    return hits


def change_warnings(root):
    """开发前提醒；收尾使用同一敏感路径判定强制提升风险。"""
    from task_card import active_cards
    hits = path_hits(changed_files(root))
    if not hits:
        return []
    warnings = []
    for card in active_cards(root):
        if card.meta.get("风险", "低") == "低":
            warnings.append(("风险提醒", card.path.name,
                             f"改动碰到敏感路径 {hits[0]}；V8 收尾将强制提高最低风险，提前评估影响"))
    return warnings
