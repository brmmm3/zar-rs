import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import download_benchmarks


class DownloadBenchmarksTests(unittest.TestCase):
    def test_latest_run_id_requires_completed_archive_benchmarks_run(self):
        response = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(
                [{"databaseId": 123, "status": "completed", "workflowName": "Archive benchmarks"}]
            ),
            stderr="",
        )
        with patch.object(download_benchmarks.subprocess, "run", return_value=response) as run:
            self.assertEqual(download_benchmarks.latest_run_id(), "123")
        self.assertEqual(
            run.call_args.args[0],
            [
                "gh",
                "run",
                "list",
                "--workflow",
                "Archive benchmarks",
                "--limit",
                "1",
                "--json",
                "databaseId,status,workflowName",
            ],
        )

        response.stdout = json.dumps(
            [{"databaseId": 124, "status": "in_progress", "workflowName": "Archive benchmarks"}]
        )
        with patch.object(download_benchmarks.subprocess, "run", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "is not completed"):
                download_benchmarks.latest_run_id()

    def test_negative_run_offset_selects_older_history_entry(self):
        response = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(
                [
                    {"databaseId": 123, "status": "completed", "workflowName": "Archive benchmarks"},
                    {"databaseId": 122, "status": "completed", "workflowName": "Archive benchmarks"},
                    {"databaseId": 121, "status": "completed", "workflowName": "Archive benchmarks"},
                ]
            ),
            stderr="",
        )
        with patch.object(download_benchmarks.subprocess, "run", return_value=response) as run:
            self.assertEqual(download_benchmarks.latest_run_id(-2), "121")
        self.assertEqual(run.call_args.args[0][6], "3")

    def test_run_offset_rejects_nonnegative_values_and_missing_history(self):
        with self.assertRaisesRegex(ValueError, "must be negative"):
            download_benchmarks.latest_run_id(1)

        response = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(
                [{"databaseId": 123, "status": "completed", "workflowName": "Archive benchmarks"}]
            ),
            stderr="",
        )
        with patch.object(download_benchmarks.subprocess, "run", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "cannot go back 1 run"):
                download_benchmarks.latest_run_id(-1)

        for value in ("0", "1"):
            with contextlib.redirect_stderr(io.StringIO()):
                with (
                    self.subTest(value=value),
                    self.assertRaises(SystemExit) as error,
                    patch.object(
                        download_benchmarks, "download_latest_benchmarks"
                    ) as download,
                ):
                    download_benchmarks.main([value])
            self.assertEqual(error.exception.code, 2)
            download.assert_not_called()

    def test_download_copies_results_corresponding_to_each_artifact(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / "doc" / "benchmarks"
            response = subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout=json.dumps(
                    [{"databaseId": 456, "status": "completed", "workflowName": "Archive benchmarks"}]
                ),
                stderr="",
            )

            def fake_run(args, **kwargs):
                if args[:3] == ["gh", "run", "list"]:
                    return response
                self.assertEqual(args[:4], ["gh", "run", "download", "456"])
                download_dir = Path(args[-1])
                artifact = download_dir / "archive-benchmark-linux-x64-duplicates"
                artifact.mkdir()
                (artifact / "benchmark-report-linux-x86_64-core-i7-gh-duplicates.md").write_text(
                    "report"
                )
                (artifact / "benchmark-charts-linux-x86_64-core-i7-gh-duplicates.svg").write_text(
                    "chart"
                )
                (artifact / "benchmark-report-linux-x86_64-core-i7-gh-icons.md").write_text(
                    "wrong dataset"
                )
                return subprocess.CompletedProcess(args=args, returncode=0)

            with (
                patch.object(download_benchmarks, "BENCHMARKS_DIR", destination),
                patch.object(download_benchmarks.subprocess, "run", side_effect=fake_run),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                copied = download_benchmarks.download_latest_benchmarks(destination)

            self.assertEqual(
                {path.name for path in copied},
                {
                    "benchmark-report-linux-x86_64-core-i7-gh-duplicates.md",
                    "benchmark-charts-linux-x86_64-core-i7-gh-duplicates.svg",
                },
            )
            self.assertEqual(
                (destination / "benchmark-report-linux-x86_64-core-i7-gh-duplicates.md").read_text(),
                "report",
            )
            self.assertFalse(
                (destination / "benchmark-report-linux-x86_64-core-i7-gh-icons.md").exists()
            )

    def test_unknown_artifact_name_has_no_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            artifact = Path(temporary) / "archive-benchmark-linux-x64-unknown"
            artifact.mkdir()
            self.assertEqual(download_benchmarks.results_for_artifact(artifact), [])


if __name__ == "__main__":
    unittest.main()
