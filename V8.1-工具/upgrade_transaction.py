"""升级事务：写前快照、原子替换、失败恢复；中断后可显式恢复。"""
import hashlib
import json
import os
import tempfile
from pathlib import Path
from zipfile import ZipFile

from upgrade_backup import validate_upgrade_paths

JOURNAL = '.agents/upgrade-transaction.json'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic_write(path, data, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None and path.exists():
        mode = path.stat().st_mode & 0o777
    fd, name = tempfile.mkstemp(prefix='.v8-upgrade-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(name, mode)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf8')


def pending(project):
    path = project / JOURNAL
    if path.exists() or path.is_symlink():
        raise SystemExit('存在未完成升级事务。停止开发、关闭其他升级进程后，运行 install.py recover <项目目录> 恢复。')


def load_snapshot(project, archive, expected):
    with ZipFile(archive) as z:
        if z.testzip() is not None or len(z.namelist()) != len(set(z.namelist())):
            raise ValueError('备份损坏或有重复路径')
        meta = json.loads(z.read('恢复清单.json'))
        originals = {rel: z.read(rel) for rel in meta['原始指纹']}
        added = meta['新增路径']
        paths = set(originals) | set(added)
        if paths != set(expected) or set(originals) & set(added) or set(z.namelist()) != set(originals) | {'恢复清单.json'}:
            raise ValueError('备份路径不匹配')
        validate_upgrade_paths(project, paths)
        if any(digest(data) != meta['原始指纹'][rel] for rel, data in originals.items()):
            raise ValueError('备份指纹不匹配')
        if set(meta['原始权限']) != set(originals):
            raise ValueError('备份权限清单不匹配')
    return originals, added, meta['原始权限']


def restore(project, archive, paths, dirs):
    originals, added, modes = load_snapshot(project, archive, paths)
    for rel, data in originals.items():
        atomic_write(project / rel, data, modes[rel])
    for rel in added:
        (project / rel).unlink(missing_ok=True)
    for rel in sorted(dirs, key=lambda x: len(Path(x).parts), reverse=True):
        # 只清理原先不存在、且确实为空的新增父目录。
        path = project / rel
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    for rel, data in originals.items():
        if (project / rel).read_bytes() != data:
            raise OSError(f'恢复核验失败：{rel}')
    if any((project / rel).exists() for rel in added):
        raise OSError('新增文件未完全移除')


def start(project, archive, paths):
    originals, added, _ = load_snapshot(project, archive, paths)
    if any((project / rel).read_bytes() != data for rel, data in originals.items()) or any((project / rel).exists() for rel in added):
        raise OSError('备份后项目已变化，停止升级')
    dirs = sorted({parent.as_posix() for rel in added for parent in Path(rel).parents
                   if parent != Path('.') and not (project / parent).exists()})
    record = {'project': str(project), 'archive': str(archive.resolve()), 'archive_sha256': digest(archive.read_bytes()),
              'paths': sorted(set(paths)), 'dirs': dirs}
    journal = project / JOURNAL
    # 排斥并行升级；创建后若进程被杀，保留恢复记录。此时尚未修改项目文件。
    with journal.open('xb') as stream:
        stream.write(json_bytes(record))
        stream.flush()
        os.fsync(stream.fileno())
    return record


def recover(project, allowed):
    journal = project / JOURNAL
    validate_upgrade_paths(project, [JOURNAL])
    record = json.loads(journal.read_text('utf8'))
    archive = Path(record['archive'])
    folder = project.parent / 'V8.1-升级备份'
    for legacy_name in ('V8.0-升级备份', f'V{7}-升级备份'):
        legacy_folder = project.parent / legacy_name
        if archive.parent == legacy_folder.resolve():
            folder = legacy_folder
            break
    if (record['project'] != str(project) or folder.is_symlink() or folder.is_junction()
            or archive.parent != folder.resolve() or archive.is_symlink() or archive.is_junction()
            or digest(archive.read_bytes()) != record['archive_sha256']):
        raise ValueError('恢复记录或备份指纹异常')
    paths, dirs = record['paths'], record['dirs']
    # 只允许当前发布底座路径及符合旧底座规则的淘汰路径。
    validate_upgrade_paths(project, allowed, paths)
    _, added, _ = load_snapshot(project, archive, paths)
    allowed_dirs = {p.as_posix() for rel in added for p in Path(rel).parents if p != Path('.')}
    if not set(dirs) <= allowed_dirs:
        raise ValueError('新增目录清单异常')
    validate_upgrade_paths(project, dirs)
    restore(project, archive, paths, dirs)
    journal.unlink()
    return archive
