import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import date
from pathlib import Path
from unittest.mock import patch

from report_test_coverage import (
    Module,
    collect_rust,
    collect_safely,
    command_failure,
    discover_modules,
    main,
    markdown,
    parse_cobertura,
    parse_coverage_py,
    parse_go_profile,
    parse_jacoco,
    parse_node_coverage,
    run,
)


class CoverageReportTests(unittest.TestCase):
    def test_discovers_package_sources_but_skips_tests_and_examples(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            crate = root / "crate"
            for relative in (
                "crate/src/lib.rs",
                "bindings/pyzarlib/python/pyzarlib/__init__.py",
                "bindings/pyzarlib/python/pyzarlib/examples/demo.py",
                "bindings/wasizarlib/nodejs/index.js",
                "bindings/wasizarlib/nodejs/examples/demo.mjs",
            ):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            packages = [{"manifest_path": str(crate / "Cargo.toml"), "name": "core"}]

            modules = discover_modules(root, packages)

            paths = {module.path.relative_to(root).as_posix() for module in modules}
            self.assertIn("crate/src/lib.rs", paths)
            self.assertIn("bindings/pyzarlib/python/pyzarlib/__init__.py", paths)
            self.assertIn("bindings/wasizarlib/nodejs/index.js", paths)
            self.assertNotIn("bindings/pyzarlib/python/pyzarlib/examples/demo.py", paths)
            self.assertNotIn("bindings/wasizarlib/nodejs/examples/demo.mjs", paths)

    def test_parses_python_coverage_paths_relative_to_binding_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "bindings/pyzarlib/python/pyzarlib/cli.py"
            module = Module("pyzarlib", "Python", path, "lines")

            parse_coverage_py(
                {
                    "files": {
                        "python/pyzarlib/cli.py": {
                            "summary": {"covered_lines": 7, "num_statements": 10}
                        }
                    }
                },
                [module],
                root / "bindings/pyzarlib",
            )

            self.assertEqual((module.covered, module.total, module.status), (7, 10, "Measured"))

    def test_maps_python_coverage_from_temporary_wheel_to_workspace_module(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module = Module(
                "pyzarlib",
                "Python",
                root / "bindings/pyzarlib/python/pyzarlib/cli.py",
                "lines",
            )

            parse_coverage_py(
                {
                    "files": {
                        "/tmp/python-packages/pyzarlib/cli.py": {
                            "summary": {"covered_lines": 5, "num_statements": 8}
                        }
                    }
                },
                [module],
                root / "bindings/pyzarlib",
            )

            self.assertEqual((module.covered, module.total), (5, 8))

    def test_parses_go_profile_using_declared_module_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "bindings/gozarlib"
            package.mkdir(parents=True)
            (package / "go.mod").write_text("module example.test/zar\n", encoding="utf-8")
            source = package / "file.go"
            source.touch()
            module = Module("gozarlib", "Go", source, "statements")

            parse_go_profile(
                "mode: set\nexample.test/zar/file.go:1.1,3.2 4 1\n",
                [module],
                root,
            )

            self.assertEqual((module.covered, module.total), (4, 4))

    def test_parses_cobertura_against_explicit_source_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "ZarLibrary.cs"
            report = root / "coverage.xml"
            report.write_text(
                '<coverage><packages><package><classes><class filename="ZarLibrary.cs">'
                '<lines><line number="1" hits="1"/><line number="2" hits="0"/></lines>'
                "</class></classes></package></packages></coverage>",
                encoding="utf-8",
            )
            module = Module("ZarLib", "C#", source, "lines")

            parse_cobertura(report, [module], "C#", root)

            self.assertEqual((module.covered, module.total), (1, 2))

    def test_parses_jacoco_sourcefile_line_counters(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "src/main/java/org/zar"
            package.mkdir(parents=True)
            source = package / "Archive.java"
            report = root / "jacoco.xml"
            report.write_text(
                '<report><package name="org/zar"><sourcefile name="Archive.java">'
                '<counter type="LINE" missed="3" covered="7"/>'
                "</sourcefile></package></report>",
                encoding="utf-8",
            )
            module = Module("jzarlib", "Java", source, "lines")

            parse_jacoco(report, [module], root)

            self.assertEqual((module.covered, module.total), (7, 10))

    def test_parses_node_percentage_without_fabricated_line_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module = Module("wasizarlib-node", "JavaScript", root / "index.js", "lines")

            parse_node_coverage(
                "ℹ index.js | 87.50 | 50.00 | 100.00\n",
                [module],
                root,
            )

            self.assertEqual(module.percent, 87.5)
            self.assertIsNone(module.covered)
            self.assertIsNone(module.total)

    def test_collector_failures_are_reported_without_aborting(self):
        module = Module("core", "Rust", Path("src/lib.rs"), "lines")

        def fail(_modules, _arg):
            raise OSError("collector unavailable")

        collect_safely([module], ("Rust",), fail, None)

        self.assertEqual(module.status, "Unavailable")
        self.assertIn("collector unavailable", module.detail)

    def test_command_failures_keep_a_bounded_diagnostic(self):
        result = subprocess.CompletedProcess(
            ["test"],
            1,
            "",
            "link command " + ("-Lunused " * 100) + "error: missing native library",
        )

        message = command_failure(result)

        self.assertIn("error: missing native library", message)
        self.assertLess(len(message), 400)
        test_failure = command_failure(
            subprocess.CompletedProcess(
                ["pytest"],
                1,
                "FAILED tests/test_cli.py::test_failure - AssertionError: wrong result",
                "",
            )
        )
        self.assertIn("tests/test_cli.py::test_failure", test_failure)

    def test_run_reports_current_command_and_exit_status(self):
        output = io.StringIO()
        completed = subprocess.CompletedProcess(["echo", "coverage"], 0, "", "")
        with (
            patch("report_test_coverage.subprocess.run", return_value=completed),
            redirect_stderr(output),
        ):
            result = run(["echo", "coverage"], cwd=Path("."))

        self.assertIs(result, completed)
        self.assertIn("Running: echo coverage", output.getvalue())
        self.assertIn("Finished with exit code 0", output.getvalue())

    def test_rust_report_retains_partial_coverage_when_tests_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "crate/src/lib.rs"
            temp = root / "temp"
            temp.mkdir()
            measured = Module("core", "Rust", source, "lines")
            uncovered = Module("core", "Rust", root / "crate/src/unused.rs", "lines")

            def fake_run(command, **_kwargs):
                if "report" in command:
                    report_path = Path(command[command.index("--output-path") + 1])
                    report_path.write_text(
                        json.dumps(
                            {
                                "data": [
                                    {
                                        "files": [
                                            {
                                                "filename": str(source),
                                                "summary": {
                                                    "lines": {"covered": 3, "count": 4}
                                                },
                                            }
                                        ]
                                    }
                                ]
                            }
                        ),
                        encoding="utf-8",
                    )
                    return subprocess.CompletedProcess(command, 0, "", "")
                return subprocess.CompletedProcess(command, 101, "", "error: test failed")

            with (
                patch("report_test_coverage.shutil.which", return_value="/usr/bin/cargo-llvm-cov"),
                patch("report_test_coverage.run", side_effect=fake_run),
            ):
                collect_rust([measured, uncovered], temp, root)

            self.assertEqual(measured.status, "Measured")
            self.assertIn("Rust workspace tests failed", measured.detail)
            self.assertEqual(uncovered.status, "Unavailable")
            self.assertIn("Rust workspace tests failed", uncovered.detail)

    def test_markdown_reports_package_and_module_results(self):
        module = Module("core", "Rust", Path("src/lib.rs"), "lines", 3, 4, status="Measured")

        report = markdown([module], date(2026, 1, 2))

        self.assertIn("Generated: 2026-01-02", report)
        self.assertIn("| core | **Package total** | Rust | 3/4 | 75.00% | Measured.", report)
        self.assertIn("| core | src/lib.rs | Rust | 3/4 | 75.00% | Measured.", report)

    def test_main_writes_report_and_returns_nonzero_for_unmeasured_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "report.md"
            module = Module("core", "Rust", root / "src/lib.rs", "lines")
            with (
                patch("report_test_coverage.workspace_packages", return_value=[]),
                patch("report_test_coverage.discover_modules", return_value=[module]),
                patch("report_test_coverage.collect_rust", side_effect=OSError("test setup failed")),
            ):
                progress = io.StringIO()
                with redirect_stderr(progress):
                    result = main(["--output", str(output)], root=root)

            self.assertEqual(result, 1)
            self.assertIn("[1/10] Discovering workspace packages", progress.getvalue())
            self.assertIn("[2/10] Collecting Rust coverage", progress.getvalue())
            self.assertIn("[10/10] Writing Markdown report", progress.getvalue())
            report = output.read_text(encoding="utf-8")
            self.assertIn("test setup failed", report)
            self.assertIn("| core | src/lib.rs | Rust |", report)


if __name__ == "__main__":
    unittest.main()
