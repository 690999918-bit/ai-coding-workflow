"""底座维护者发布母版前更新便携钩子和文件指纹，业务项目无需运行。"""

import os

from install import BASE, MANIFEST, PROJECT_CARD, base_files, base_version, read_project_card
from scaffold import build_adapters, dump_json, sha256


def main():
    card = read_project_card(BASE)
    if (BASE / ".git").exists() or card.get("project_id") or card["slug"] != "unnamed":
        raise SystemExit("母版目录已有项目，请先核对来源")
    if card["version"] != base_version():
        raise SystemExit("母版项目小卡与 VERSION 版本不一致")
    for rel in base_files(include_templates=True):
        if rel.startswith(("2-代码区/", "1-中文记忆库/正在干的活/", "1-中文记忆库/历史归档/", "1-中文记忆库/会话交接/")):
            if not rel.endswith("/.gitkeep"):
                raise SystemExit(f"母版混入项目文件，停止发布：{rel}")
    os.environ.setdefault("V8_HOOK_PYTHON", "python")
    adapters = build_adapters()
    for rel, data in adapters.items():
        dump_json(BASE / rel, data)
    paths = [*base_files(include_templates=True), PROJECT_CARD, *adapters]
    managed = {rel: sha256(BASE / rel) for rel in paths}
    dump_json(BASE / MANIFEST, {"seed": True, "version": base_version(), "files": managed})
    print(f"母版 {base_version()}，已登记 {len(managed)} 个文件")


if __name__ == "__main__":
    main()
