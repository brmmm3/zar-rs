import contextlib
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import clear


class ClearTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def make_directory(self, path):
        directory = self.root / path
        directory.mkdir(parents=True)
        (directory / "file").write_text("data")
        return directory

    def test_removes_requested_directories_and_preserves_other_files(self):
        removed = [
            "bindings/csharp/project/bin",
            "bindings/csharp/project/obj",
            "bindings/jzarlib-ffm/target",
            "bindings/jzarlib-jni/target",
            "bindings/wasizarlib/nodejs/dist",
            "bindings/wasizarlib/nodejs/node_modules",
            "app/__pycache__",
            "app/.pytest_cache",
            "testresults",
            "tmpdata",
            "userdata",
            "testdata/generated",
        ]
        kept = ["app/bin", "app/obj", "app/nodejs/dist", "bindings/other/target"]
        for path in removed + kept:
            self.make_directory(path)
        (self.root / "testdata/archive.zar").write_text("archive")
        with patch.object(clear.subprocess, "run") as cargo, contextlib.redirect_stdout(io.StringIO()):
            clear.clear_repository(self.root)
        cargo.assert_called_once_with(["cargo", "clean"], cwd=self.root, check=True)
        for path in removed:
            self.assertFalse((self.root / path).exists(), path)
        for path in kept:
            self.assertTrue((self.root / path / "file").exists(), path)
        self.assertTrue((self.root / "testdata/archive.zar").exists())

    def test_dry_run_and_cargo_failure_leave_directories_untouched(self):
        directory = self.make_directory("testresults")
        with patch.object(clear.subprocess, "run") as cargo, contextlib.redirect_stdout(io.StringIO()):
            clear.clear_repository(self.root, dry_run=True)
        cargo.assert_not_called()
        self.assertTrue(directory.exists())
        with patch.object(clear.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "cargo")):
            with self.assertRaises(subprocess.CalledProcessError):
                clear.clear_repository(self.root)
        self.assertTrue(directory.exists())

    def test_does_not_follow_symlinked_directories(self):
        with tempfile.TemporaryDirectory() as external:
            outside = Path(external)
            (outside / "__pycache__").mkdir()
            try:
                (self.root / "linked").symlink_to(outside, target_is_directory=True)
                (self.root / "testresults").symlink_to(outside, target_is_directory=True)
            except OSError as error:
                self.skipTest(f"Cannot create directory symlinks: {error}")
            with patch.object(clear.subprocess, "run"), contextlib.redirect_stdout(io.StringIO()):
                clear.clear_repository(self.root)
            self.assertTrue((outside / "__pycache__").is_dir())
            self.assertTrue((self.root / "testresults").is_symlink())


if __name__ == "__main__":
    unittest.main()
