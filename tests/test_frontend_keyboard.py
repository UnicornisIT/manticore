"""Run the shipped JavaScript keyboard regressions using Node's built-in test runner."""

from pathlib import Path
import shutil
import subprocess
import unittest


NODE = shutil.which('node')
PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_TESTS_DIR = PROJECT_ROOT / 'tests' / 'frontend'


def discover_frontend_test_files() -> list[Path]:
    return sorted(FRONTEND_TESTS_DIR.glob('*.test.cjs'))


class FrontendKeyboardTests(unittest.TestCase):
    def test_discovers_all_frontend_cjs_suites(self):
        discovered = discover_frontend_test_files()
        names = [path.name for path in discovered]
        self.assertTrue(names)
        self.assertEqual(names, sorted(p.name for p in FRONTEND_TESTS_DIR.glob('*.test.cjs')))
        expected_suites = {
            'desktop_updater.test.cjs',
            'live_search.test.cjs',
            'management.test.cjs',
            'row_actions.test.cjs',
            'search_shortcut.test.cjs',
            'student_transfer.test.cjs',
            'students_group_filter.test.cjs',
            'students_migration_datepicker.test.cjs',
        }
        self.assertTrue(expected_suites.issubset(set(names)))

    @unittest.skipUnless(NODE, 'Node.js is required for frontend regressions')
    def test_frontend_cjs_regressions(self):
        for test_file in discover_frontend_test_files():
            with self.subTest(suite=test_file.name):
                result = subprocess.run(
                    [NODE, '--test', str(test_file)],
                    cwd=PROJECT_ROOT,
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    timeout=30,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
