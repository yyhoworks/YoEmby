"""Regression tests for the incremental scope and runtime retirement gate."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import change_scope


class ChangeScopeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.addon = self.root / "demo-addon"
        self.addon.mkdir()
        self.manifest = self.root / change_scope.RETIREMENT_LIST
        self.manifest.parent.mkdir()
        self.manifest.write_text("ce_opt/old.py\n", encoding="utf-8")

    def scope_errors(self, *, stats="", deleted="", untracked="", previous=None):
        results = [
            subprocess.CompletedProcess([], 0, "commit\n"),
            subprocess.CompletedProcess([], 0, stats),
            subprocess.CompletedProcess([], 0, deleted),
            subprocess.CompletedProcess([], 0, untracked),
            subprocess.CompletedProcess([], 0 if previous is not None else 128, previous or ""),
        ]
        errors = []
        with patch.object(change_scope, "_git", side_effect=results):
            change_scope.check_change_scope(self.root, self.addon, "HEAD", {"ce_opt/old.py"}, errors)
        return errors

    def test_growth_limit_counts_only_net_lines_in_upstream_python(self):
        errors = self.scope_errors(stats="\0".join((
            "105\t25\thelper/at_limit.py",
            "300\t0\tce_opt/extension.py",
            "300\t0\tresources/settings.xml",
            "81\t0\thelper/oversized.py",
            "",
        )))
        self.assertEqual(len(errors), 1)
        self.assertIn("helper/oversized.py gained 81 net lines", errors[0])

    def test_untracked_python_cannot_skip_growth_check(self):
        (self.addon / "large.py").write_text("pass\n" * 81, encoding="utf-8")
        errors = self.scope_errors(untracked="demo-addon/large.py\0")
        self.assertEqual(len(errors), 1)
        self.assertIn("large.py gained 81 net lines", errors[0])

    def test_deleted_runtime_paths_require_exact_registration(self):
        errors = self.scope_errors(deleted="ce_opt/old.py\0resources/removed.xml\0")
        self.assertEqual(len(errors), 1)
        self.assertIn("Register deleted runtime path", errors[0])
        self.assertIn("resources/removed.xml", errors[0])

    def test_previous_retirement_paths_cannot_be_dropped(self):
        errors = self.scope_errors(previous="ce_opt/old.py\nresources/older.xml\n")
        self.assertEqual(len(errors), 1)
        self.assertIn("Keep previously retired runtime path", errors[0])
        self.assertIn("resources/older.xml", errors[0])

    def test_retired_file_is_rejected_in_source_and_zip(self):
        retired_file = self.addon / "ce_opt/old.py"
        retired_file.parent.mkdir()
        retired_file.write_text("pass\n", encoding="utf-8")
        package = self.root / "release.zip"
        with ZipFile(package, "w") as archive:
            archive.writestr("demo-addon/addon.xml", "<addon/>")
            archive.writestr("demo-addon/ce_opt/old.py", "pass\n")
        errors = []
        change_scope.check_retired_runtime(self.root, self.addon, package, errors)
        self.assertEqual(len(errors), 2)
        self.assertIn("still present in source", errors[0])
        self.assertIn("still present in release ZIP", errors[1])

    def test_retirement_list_rejects_traversal_and_duplicates(self):
        self.manifest.write_text("ce_opt/old.py\n../outside.py\nce_opt/old.py\n", encoding="utf-8")
        errors = []
        paths = change_scope.check_retired_runtime(self.root, self.addon, None, errors)
        self.assertEqual(paths, {"ce_opt/old.py"})
        self.assertEqual(len(errors), 2)


if __name__ == "__main__":
    unittest.main()
