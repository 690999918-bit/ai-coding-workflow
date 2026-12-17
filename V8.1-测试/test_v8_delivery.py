"""V8 交付门禁端到端测试：真实 Git 与业务测试命令，不调用模型。"""
import json
import re
import sys
from testlib import V8Base, raw_run, run

APP = '2-代码区/demo-project/app.py'
TEST = '2-代码区/demo-project/tests/test_behavior.py'


class DeliveryTest(V8Base):
    def setUp(self):
        super().setUp()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Local test')
        self.git('config', 'user.email', 'local@example.invalid')
        self.write(APP, 'def total():\n    return 1\n')
        self.write(TEST, 'import runpy\nfrom pathlib import Path\nassert runpy.run_path(str(Path(__file__).parents[1] / "app.py"))["total"]() >= 1\n')
        self.config(f'python -B {TEST}')
        if sys.platform != 'win32':
            for name in ('pre-commit', 'commit-msg'):
                p = self.project / '.agents/hooks' / name
                p.chmod(p.stat().st_mode | 0o111)
        self.git('add', '.')
        self.git('commit', '-qm', 'test baseline')
        self.git('config', 'core.hooksPath', '.agents/hooks')

    def config(self, command):
        cfg = json.loads((self.project / '.agents/project.json').read_text('utf8'))
        cfg['check_cmd'] = command
        self.write('.agents/project.json', json.dumps(cfg, ensure_ascii=False))

    def git(self, *args, ok=True):
        r = raw_run(['git', *args], cwd=self.project)
        if ok:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def new(self, risk='低'):
        r = self.ledger('new', '计算结果调整', '--goal', '计算结果符合需求', '--developer', 'developer-one', '--risk', risk)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return re.search(r'已建单 (\d{8}-\d{2})', r.stdout).group(1)

    def finish(self, key, ok=True):
        r = self.ledger('finish', key, '使用测试脚本运行实际计算入口并核对返回值')
        if ok:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        else:
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def modify(self, value=2):
        self.write(APP, f'def total():\n    return {value}\n')
        self.git('add', APP)

    def fingerprint(self, key):
        return re.search(r'验收指纹：([0-9a-f]{64})', self.card_path(key).read_text('utf8')).group(1)

    def review(self, key, reviewer='reviewer-two', version=None, reject=False):
        args = ['review', key, '独立检查差异和验收证据，测试覆盖计算入口', '--reviewer', reviewer, '--version', version or self.fingerprint(key)]
        if reject:
            args.append('--reject')
        return self.ledger(*args)

    def stage_card(self, key):
        self.git('add', str(self.card_path(key).relative_to(self.project)))

    def test_low_risk_full_cycle(self):
        key = self.new()
        self.modify()
        r = self.finish(key)
        self.assertIn('项目快查通过（暂存快照）', r.stdout)
        self.assertEqual(r.stdout.count('项目快查通过'), 1)
        self.assertIn('状态：待验收', self.card_path(key).read_text('utf8'))
        self.assertNotEqual(self.ledger('archive', key).returncode, 0)
        self.stage_card(key)
        self.git('commit', '-m', f'fix: [{key}] 调整计算结果')
        report = run(['.agents/scripts/delivery.py', 'report', key], cwd=self.project)
        self.assertIn('可以体验验收', report.stdout)
        self.assertNotEqual(self.ledger('archive', key).returncode, 0)
        self.assertEqual(self.ledger('archive', key, '--owner-confirm', f'确认验收 {key}').returncode, 0)
        self.assertTrue(self.card_path(key, archived=True).is_file())

    def test_failed_real_test_blocks(self):
        key = self.new()
        self.modify(0)
        self.assertIn('快查未通过', self.finish(key, False).stdout)
        self.assertIn('状态：开发中', self.card_path(key).read_text('utf8'))
        self.assertNotEqual(self.ledger('set', key, '待验收').returncode, 0)
        self.stage_card(key)
        self.assertNotEqual(self.git('commit', '-m', f'fix: [{key}] 调整计算结果', ok=False).returncode, 0)

    def test_missing_and_trivial_test_block(self):
        key = self.new()
        self.modify()
        for command in ('', 'git --version'):
            self.config(command)
            self.git('add', '.agents/project.json')
            self.finish(key, False)
        self.assertIn('状态：开发中', self.card_path(key).read_text('utf8'))

    def test_risk_floor_review_binding_and_independence(self):
        key = self.new()
        self.write('2-代码区/demo-project/backend/modules/auth.py', 'def allowed():\n    return False\n')
        self.git('add', '2-代码区/demo-project/backend/modules/auth.py')
        r = self.finish(key)
        self.assertIn('提高为高', r.stdout)
        self.assertIn('状态：待审核', self.card_path(key).read_text('utf8'))
        self.assertNotEqual(self.ledger('risk', key, '低').returncode, 0)
        self.assertNotEqual(self.ledger('set', key, '待验收').returncode, 0)
        packet = run(['.agents/scripts/review_packet.py', key], cwd=self.project)
        self.assertEqual(packet.returncode, 0, packet.stdout + packet.stderr)
        self.assertIn(self.fingerprint(key), packet.stdout)
        self.assertNotEqual(self.review(key, reviewer='developer-one').returncode, 0)
        self.assertNotEqual(self.review(key, version='0'*64).returncode, 0)
        r = self.review(key)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.stage_card(key)
        self.assertEqual(self.check('--staged').returncode, 0)
        self.modify()
        self.assertNotEqual(self.check('--staged').returncode, 0)
        self.assertNotEqual(self.git('commit', '-m', f'fix: [{key}] 修改权限', ok=False).returncode, 0)

    def test_reject_and_rework(self):
        key = self.new('中')
        self.modify()
        self.finish(key)
        r = self.review(key, reject=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('状态：开发中', self.card_path(key).read_text('utf8'))
        self.assertNotIn('验收指纹：', self.card_path(key).read_text('utf8'))
        self.modify(3)
        self.finish(key)
        self.assertEqual(self.review(key).returncode, 0)

    def test_unstaged_and_other_task_block(self):
        key = self.new()
        self.modify()
        self.write('2-代码区/demo-project/extra.py', 'x = 1\n')
        self.assertIn('未暂存', self.finish(key, False).stdout)
        (self.project / '2-代码区/demo-project/extra.py').unlink()
        other = self.new()
        self.stage_card(other)
        self.assertIn('其他任务单', self.finish(key, False).stdout)

    def test_evidence_tamper_invalidates(self):
        key = self.new()
        self.modify()
        self.finish(key)
        self.ledger('evidence', key, '1', '未经重新测试的替换证据')
        self.stage_card(key)
        self.assertNotEqual(self.check('--staged').returncode, 0)
        report = run(['.agents/scripts/delivery.py', 'report', key], cwd=self.project)
        self.assertIn('尚不能交付', report.stdout)

    def test_no_card_commit_blocked(self):
        self.modify()
        self.assertNotEqual(self.check('--staged').returncode, 0)
        self.assertNotEqual(self.git('commit', '-m', 'fix: [20261216-01] 修改功能', ok=False).returncode, 0)
