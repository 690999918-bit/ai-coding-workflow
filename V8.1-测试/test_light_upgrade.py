"""精简定位和送审材料回归。"""
import re
from testlib import V8Base, run, INSTALL, raw_run


class LightUpgradeTest(V8Base):
    def test_stdlib_preloaded(self):
        result = run(['-c', 'import secrets,runpy; runpy.run_path("install.py",run_name="__main__")', '--help'], INSTALL.parent)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_multi_locate(self):
        self.write('2-代码区/demo-project/src/logic.py', 'def export_report():\n    return 1\n\ndef validate_order():\n    return 2\n')
        result = run(['.agents/scripts/locate.py', 'export', '--also', 'report', '--also', 'validate'], self.project)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count('def export_report'), 1, result.stdout)
        self.assertIn('def validate_order', result.stdout)

    def test_review_packet_read_only(self):
        self.fixture_baseline()
        key = self.new_card(("导出能成功",), title="中风险测试")
        self.ledger("risk", key, "中")
        self.assertNotEqual(run(['.agents/scripts/review_packet.py', key], self.project).returncode, 0)
        self.fixture_change()
        self.fixture_finish(key, "使用样例数据运行计算脚本并核对返回值")
        path = self.card_path(key)
        before = path.read_bytes()
        result = run(['.agents/scripts/review_packet.py', key], self.project)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('导出能成功', result.stdout)
        self.assertIn('V8 验收指纹', result.stdout)
        self.assertNotIn('进度和证据', result.stdout)
        self.assertEqual(before, path.read_bytes())

    def test_review_packet_staged_diff(self):
        self.fixture_baseline()
        key = self.new_card(("导出能成功",), title="中风险测试")
        self.ledger("risk", key, "中")
        self.fixture_change()
        self.fixture_finish(key, "运行样例验证计算返回值")
        result = run(['.agents/scripts/review_packet.py', key], self.project)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(self.fixture_source, result.stdout)
        self.assertIn('暂存差异指纹', result.stdout)
        self.assertNotIn('return 2', result.stdout)
        self.write('2-代码区/demo-project/src/other.py', 'x = 1\n')
        self.assertNotEqual(run(['.agents/scripts/review_packet.py', key], self.project).returncode, 0)

