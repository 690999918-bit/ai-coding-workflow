"""升级前只备份会改动的底座文件和配置，保留项目相对路径。"""

import hashlib
import json
from datetime import datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from secret_scan import SECRET_FILE, scan_text


def validate_upgrade_paths(project, active, managed=()):
    """旧记录只允许清理底座专属目录的淘汰文件，不把项目代码当成底座。"""
    for rel in set(active).union(managed):
        path = Path(rel)
        if (not rel or path.anchor or ".." in path.parts or path.as_posix() != rel
                or "\\" in rel or ":" in rel or SECRET_FILE.match(path.name)):
            raise SystemExit(f"底座路径异常，请核对安装记录：{rel}")
        if rel not in active and not rel.startswith((".agents/scripts/", ".agents/hooks/",
                                                     ".agents/templates/", "规则/")):
            raise SystemExit(f"旧记录包含非底座路径，请核对：{rel}")
        target = project
        for part in path.parts:
            target = target / part
            if target.is_symlink() or target.is_junction():
                raise SystemExit(f"底座路径包含链接，请核对：{rel}")


def backup_upgrade(project, plan, manifest, card):
    folder = project.parent / "V8.1-升级备份"
    if folder == project or folder.is_symlink() or folder.is_junction():
        raise SystemExit(f"升级备份目录异常，项目未改动：{folder}")
    originals, added, modes = {}, [], {}
    for rel in [manifest, card, *plan["update"], *plan["remove"], *plan["adapters"], *plan["add"]]:
        path = project / rel
        if not path.exists():
            added.append(rel)
            continue
        data = path.read_bytes()
        if scan_text(rel, data.decode("utf8", errors="replace"), {}):
            raise SystemExit(f"备份前发现疑似凭据，项目未改动，请核对：{rel}")
        originals[rel] = data
        modes[rel] = path.stat().st_mode & 0o777
    folder.mkdir(exist_ok=True)
    archive = folder / f"{project.name}-{datetime.now():%Y%m%d-%H%M%S-%f}.zip"
    with ZipFile(archive, "x", ZIP_DEFLATED) as backup:
        for rel, data in originals.items():
            backup.writestr(rel, data)
        backup.writestr("恢复清单.json", json.dumps({"新增路径": added, "原始指纹": {rel: hashlib.sha256(data).hexdigest() for rel, data in originals.items()}, "原始权限": modes}, ensure_ascii=False, indent=2))
    return archive
