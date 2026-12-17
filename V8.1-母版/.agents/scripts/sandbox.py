"""按需操作系统隔离。Linux 依赖 bubblewrap；Windows 使用 Windows Sandbox。失败不降级裸跑。"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

from common import find_root


def linux_command(root, argv, backend):
    # 不挂宿主根、用户 HOME、宿主临时目录或 socket；项目只读。
    cmd = [backend, '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
           '--clearenv', '--setenv', 'PATH', '/usr/local/bin:/usr/bin:/bin',
           '--setenv', 'HOME', '/tmp', '--setenv', 'LANG', 'C.UTF-8',
           '--setenv', 'PYTHONDONTWRITEBYTECODE', '1', '--proc', '/proc', '--dev', '/dev',
           '--tmpfs', '/tmp', '--dir', '/etc', '--dir', '/workspace']
    for name in ('/usr', '/bin', '/sbin', '/lib', '/lib64'):
        if Path(name).exists():
            cmd += ['--ro-bind', name, name]
    for name in ('/etc/ld.so.cache', '/etc/localtime', '/etc/nsswitch.conf'):
        if Path(name).is_file():
            cmd += ['--ro-bind', name, name]
    cmd += ['--ro-bind', str(root), '/workspace', '--chdir', '/workspace', '--', *argv]
    return cmd


def windows_config(root):
    config = ET.Element('Configuration')
    for key, value in {'Networking':'Disable', 'vGPU':'Disable', 'ClipboardRedirection':'Disable',
                       'PrinterRedirection':'Disable', 'AudioInput':'Disable', 'VideoInput':'Disable',
                       'ProtectedClient':'Enable'}.items():
        ET.SubElement(config, key).text = value
    folder = ET.SubElement(ET.SubElement(config, 'MappedFolders'), 'MappedFolder')
    ET.SubElement(folder, 'HostFolder').text = str(root)
    ET.SubElement(folder, 'SandboxFolder').text = r'C:\V8Project'
    ET.SubElement(folder, 'ReadOnly').text = 'true'
    return ET.tostring(config, encoding='unicode')


def run_linux(root, argv):
    backend = shutil.which('bwrap') if sys.platform.startswith('linux') else None
    if not backend:
        print('隔离不可用：需要 Linux bubblewrap 及允许的用户命名空间；未执行命令。', file=sys.stderr)
        return 2
    # 不转交宿主环境、stdin 或额外文件描述符。bwrap 失败时直接返回，不裸跑。
    return subprocess.run(linux_command(root, argv, backend), env={'PATH':'/usr/bin:/bin'},
                          stdin=subprocess.DEVNULL, close_fds=True, check=False).returncode


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', help='指定项目根目录')
    subs = p.add_subparsers(dest='mode', required=True)
    subs.add_parser('status')
    run = subs.add_parser('run', help='Linux：只读项目、断网、临时目录可写')
    run.add_argument('command', nargs=argparse.REMAINDER)
    win = subs.add_parser('windows', help='Windows：启动断网、只读映射的 Windows Sandbox')
    win.add_argument('--config-only', action='store_true', help='只生成配置，不启动')
    args = p.parse_args()
    root = Path(args.root).resolve(strict=True) if args.root else find_root()
    if not root.is_dir() or not (root / '.agents/project.json').is_file():
        p.error('不是 V8.0 项目根目录')
    if args.mode == 'status':
        if sys.platform.startswith('linux'):
            backend = shutil.which('bwrap')
            if backend:
                rc = run_linux(root, ['/bin/true'])
                print('Linux 隔离探测：' + ('通过' if rc == 0 else '失败'))
                return rc
            print('Linux bubblewrap 未安装；隔离不可用')
        elif os.name == 'nt':
            print('Windows Sandbox：需启用系统可选功能；只有实际启动后才确认可用')
        else:
            print('本平台未提供隔离后端；请使用客户端原生沙箱或虚拟机')
        return 2
    if args.mode == 'run':
        argv = args.command
        if argv and argv[0] == '--':
            argv = argv[1:]
        if not argv:
            p.error('缺少命令')
        return run_linux(root, argv)
    if os.name != 'nt' and not args.config_only:
        p.error('Windows Sandbox 只能在支持的 Windows 主机上启动')
    folder = Path(tempfile.mkdtemp(prefix='v8-sandbox-'))
    path = folder / 'project.wsb'
    path.write_text(windows_config(root), encoding='utf8')
    print(f'配置：{path}')
    if not args.config_only:
        try:
            os.startfile(str(path))
        except OSError as exc:
            print(f'隔离启动失败：{exc}', file=sys.stderr)
            return 2
        print('已请求系统启动；请确认沙箱成功打开，不表示系统功能已验证。')
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
