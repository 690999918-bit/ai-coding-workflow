"""稳健性回归：精确去重、冲突、隔离失败关闭、升级事务。"""
import argparse
import importlib
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from testlib import INSTALL, ROOT, V8Base, run, raw_run

sys.path.insert(0, str(INSTALL.parent))
import install
from upgrade_transaction import JOURNAL, start
from upgrade_backup import backup_upgrade

MEM = '1-中文记忆库/'
ACTIVE = MEM + '02-当前有效业务规则.md'
BANNED = MEM + '03-已取消与禁止恢复.md'

class RobustTest(V8Base):
    def memory(self, *args):
        return run(['.agents/scripts/memory_health.py', *args], cwd=self.project)

    def test_exact_dedup_readonly_and_apply(self):
        text = '# 规则\n- [order.limit] 10 · 任务A\n- [order.limit] 10 · 任务A\n- 已失效 历史\n- 已失效 历史\n'
        path = self.write(ACTIVE, text)
        self.assertEqual(self.memory().returncode, 1)
        self.assertEqual(path.read_text('utf8'), text)
        r = self.memory('--apply')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(path.read_text('utf8').count('任务A'), 1)
        self.assertEqual(path.read_text('utf8').count('已失效'), 2)
        self.assertEqual(self.memory('--apply').returncode, 0)

    def test_conflict_detected_without_rewriting(self):
        text = '# 规则\n- [order.limit] 10 · 任务A\n- [order.limit] 20 · 任务B\n'
        path = self.write(ACTIVE, text)
        self.write(BANNED, '# 禁恢复\n- [order.limit] 禁用 · 任务C\n')
        for r in (self.memory('--apply'), self.check()):
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn('不同有效值', r.stdout)
            self.assertIn('同时有效和禁止恢复', r.stdout)
        self.assertEqual(path.read_text('utf8'), text)

    def test_plain_conflict_and_code_block(self):
        self.write(ACTIVE, '# 规则\n- 自动退款 · 任务A\n```md\n- 示例\n- 示例\n```\n')
        self.write(BANNED, '# 禁恢复\n- 自动退款 · 日期 · 任务B\n')
        r = self.memory()
        self.assertEqual(r.returncode, 1)
        self.assertIn('同名条目', r.stdout)
        self.assertNotIn('重复', r.stdout)

    def test_rollback_after_partial_write(self):
        self.write('2-代码区/demo-project/owner.py', 'value = 42\n')
        self.write(ACTIVE, '# 用户记忆\n- 保留我\n')
        (self.project / 'AGENTS.md').unlink()
        path = self.project / 'VERSION'
        path.write_text('0.0.0\n', encoding='utf8')
        manifest_path = self.project / install.MANIFEST
        manifest = json.loads(manifest_path.read_text('utf8'))
        manifest['files']['VERSION'] = install.sha256(path)
        manifest['version'] = '0.0.0'
        manifest_path.write_text(json.dumps(manifest), encoding='utf8')
        before = {p.relative_to(self.project).as_posix():p.read_bytes() for p in self.project.rglob('*') if p.is_file()}
        original = install.atomic_write
        calls = []
        def fail_on_second(*args):
            calls.append(args[0])
            if len(calls) == 2:
                raise OSError('故障注入')
            return original(*args)
        with patch.object(install, 'atomic_write', side_effect=fail_on_second):
            with self.assertRaisesRegex(SystemExit, '已自动回滚'):
                install.cmd_upgrade(argparse.Namespace(project=str(self.project), dry_run=False))
        after = {p.relative_to(self.project).as_posix():p.read_bytes() for p in self.project.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        self.assertFalse((self.project / JOURNAL).exists())

    def test_explicit_recover_interrupted(self):
        (self.project / 'AGENTS.md').unlink()
        _, plan, _, _ = install.plan_upgrade(self.project)
        paths = [install.MANIFEST, install.PROJECT_CARD, *plan['update'], *plan['add'], *plan['remove'], *plan['adapters']]
        archive = backup_upgrade(self.project, plan, install.MANIFEST, install.PROJECT_CARD)
        start(self.project, archive, paths)
        before = (self.project / install.PROJECT_CARD).read_bytes()
        self.write('AGENTS.md', 'partial upgrade')
        self.write(install.PROJECT_CARD, 'broken')
        r = run([INSTALL, 'upgrade', self.project], cwd=ROOT)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('recover', r.stderr)
        r = run([INSTALL, 'recover', self.project], cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.project / install.PROJECT_CARD).read_bytes(), before)
        self.assertFalse((self.project / 'AGENTS.md').exists())
        self.assertFalse((self.project / JOURNAL).exists())

    def test_field_conflict(self):
        self.write(MEM + '05-公共字段库.md', '# 字段\n| 金额 | amount | int | 分 | 实收 | A | task1 |\n| 金额 | amount | float | 元 | 实收 | B | task2 |\n| 金额 | money | int | 分 | 实收 | B | task3 |\n')
        r = self.memory()
        self.assertEqual(r.returncode, 1)
        self.assertIn('定义不同', r.stdout)
        self.assertIn('不同英文名', r.stdout)

    def test_staged_memory_conflict(self):
        self.assertEqual(raw_run(['git', 'init', '-q'], cwd=self.project).returncode, 0)
        self.write(ACTIVE, '# 规则\n- [order.limit] 10 · A\n- [order.limit] 20 · B\n')
        self.assertEqual(raw_run(['git', 'add', '.'], cwd=self.project).returncode, 0)
        r = self.check('--staged')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('不同有效值', r.stdout)

    def test_isolated_quick_fails_closed(self):
        sys.path.insert(0, str(ROOT / 'V8.1-母版/.agents/scripts'))
        from check import run_quick
        with patch('shutil.which', return_value=None):
            rc, message = run_quick(self.project, 'echo DO_NOT_RUN', True)
        self.assertEqual(rc, 1)
        self.assertIn('未执行', message)
        self.assertNotIn('DO_NOT_RUN', message)

    def test_sandbox_windows_config(self):
        sys.path.insert(0, str(ROOT / 'V8.1-母版/.agents/scripts'))
        import sandbox
        xml = ET.fromstring(sandbox.windows_config(self.project))
        self.assertEqual(xml.findtext('Networking'), 'Disable')
        self.assertEqual(xml.findtext('ClipboardRedirection'), 'Disable')
        self.assertEqual(xml.findtext('MappedFolders/MappedFolder/ReadOnly'), 'true')
        self.assertEqual(xml.findtext('MappedFolders/MappedFolder/HostFolder'), str(self.project))
        command = sandbox.linux_command(self.project, ['python3', '--version'], '/usr/bin/bwrap')
        self.assertIn('--unshare-all', command)
        self.assertIn('--clearenv', command)
        self.assertEqual(command[-2:], ['python3', '--version'])
        with patch.object(sandbox.shutil, 'which', return_value=None), patch.object(sandbox.subprocess, 'run') as proc:
            self.assertEqual(sandbox.run_linux(self.project, ['python3', '--version']), 2)
            proc.assert_not_called()

    @unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('bwrap'), '无 Linux bubblewrap 后端')
    def test_real_linux_sandbox(self):
        script = '.agents/scripts/sandbox.py'
        r = run([script, 'status'], cwd=self.project)
        if r.returncode != 0:
            self.skipTest('宿主不允许用户命名空间')
        code = "import pathlib; p=pathlib.Path('/workspace/forbidden-write'); assert not pathlib.Path('/root/.ssh').exists(); p.write_text('no')"
        r = run([script, 'run', '--', 'python3', '-c', code], cwd=self.project)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.project / 'forbidden-write').exists())
