import argparse
import json
import os
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.benchmark_streaming_api as benchmark
from scripts.benchmark_streaming_api import (
    download_command,
    format_endpoint,
    upload_command,
    validate_mode_arguments,
    write_endpoint_config,
)


@pytest.mark.parametrize(("platform", "suffix"), [("win32", ".exe"), ("linux", "")])
def test_executable_uses_platform_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, suffix: str
) -> None:
    monkeypatch.setattr(benchmark.sys, "platform", platform)
    assert benchmark.executable(tmp_path, "zarclient") == tmp_path / f"zarclient{suffix}"


def test_shaped_proxy_transfers_and_closes_active_connections() -> None:
    class Echo(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            while data := self.request.recv(1024):
                self.request.sendall(data)

    with socketserver.TCPServer(("127.0.0.1", 0), Echo) as server:
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        client = None
        try:
            with benchmark.ShapedProxy(server.server_address[1], 0.05) as proxy:
                client = socket.create_connection(proxy.server_address, timeout=5)
                payload = b"x" * 1024
                started = time.monotonic()
                client.sendall(payload)
                received = bytearray()
                while len(received) < len(payload):
                    data = client.recv(len(payload) - len(received))
                    assert data
                    received.extend(data)
                assert received == payload
                assert time.monotonic() - started >= 0.2
            assert client.recv(1) == b""
        finally:
            if client is not None:
                client.close()
            server.shutdown()
            server_thread.join()


def test_windows_worker_uses_proxy_without_linux_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(benchmark, "ROOT", tmp_path)
    monkeypatch.setattr(benchmark.sys, "platform", "win32")
    monkeypatch.setattr(benchmark, "free_port", lambda: 43123)
    monkeypatch.setattr(
        benchmark, "server_credentials", lambda work, helper: (work / "cert", work / "key", work / "ca", "hash")
    )
    monkeypatch.setattr(benchmark, "wait_for_server", lambda *args: None)
    monkeypatch.setattr(benchmark, "stop_server", lambda process: None)
    monkeypatch.setattr(
        benchmark, "command_result", lambda *args, **kwargs: pytest.fail("unexpected Linux command")
    )

    class Proxy:
        def __init__(self, port: int, rate: int) -> None:
            assert (port, rate) == (43123, 100)
            self.server_address = ("127.0.0.1", 43124)

        def __enter__(self) -> "Proxy":
            return self

        def __exit__(self, *args: object) -> None:
            pass

    monkeypatch.setattr(benchmark, "ShapedProxy", Proxy)

    def start_server(command: list[str], **kwargs: object) -> SimpleNamespace:
        config = json.loads(Path(command[2]).read_text(encoding="utf-8"))
        assert config["bind"] == "127.0.0.1:43123"
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(benchmark.subprocess, "Popen", start_server)
    observed: list[str] = []

    def transfer(rate: int, client: Path, config: Path, zarc: Path, work: Path, remote: Path) -> None:
        observed.append(json.loads(config.read_text(encoding="utf-8"))["address"])

    monkeypatch.setattr(benchmark, "run_transfer_suite", transfer)
    binaries = [tmp_path / name for name in ("server.exe", "client.exe", "zarc.exe", "helper.exe")]
    for binary in binaries:
        binary.touch()

    benchmark.run_worker(100, *binaries)
    assert observed == ["127.0.0.1:43124"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows benchmark integration")
def test_windows_worker_with_real_binaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = os.environ.get("ZAR_BENCHMARK_TEST_RELEASE")
    if not release or not shutil.which("openssl"):
        pytest.skip("set ZAR_BENCHMARK_TEST_RELEASE and install openssl")
    target = Path(release)
    binaries = [
        target / "zarserver.exe",
        target / "zarclient.exe",
        target / "zarc.exe",
        target / "examples" / "streaming_user.exe",
    ]
    if not all(binary.is_file() for binary in binaries):
        pytest.skip("release benchmark binaries are unavailable")
    source = tmp_path / "source"
    for folder in ("Documentation", "include", "kernel", "mm"):
        (source / folder).mkdir(parents=True)
        (source / folder / "example.c").write_text(f"/* {folder} */\n", encoding="ascii")
    data = tmp_path / "testdata"
    data.mkdir()
    archive = data / "linux-4.0.1.zar"
    subprocess.run(
        [str(binaries[2]), "create", "--no-config", "--no-progress", str(archive), str(source)],
        check=True,
        capture_output=True,
    )
    shutil.copyfile(archive, data / "linux-6.18.67-built.zar")
    shutil.copyfile(archive, data / "archive_with_history.zar")
    monkeypatch.setattr(benchmark, "ROOT", tmp_path)
    run_command = benchmark.command_result
    extracts: list[list[str]] = []

    def capture_extract(command: list[str], *, capture: bool = False) -> str:
        if len(command) > 1 and command[1] == "extract":
            extracts.append(command)
        return run_command(command, capture=capture)

    monkeypatch.setattr(benchmark, "command_result", capture_extract)
    benchmark.run_worker(100, *binaries)
    assert len(extracts) == 1
    assert "--symlinks" not in extracts[0]


@pytest.mark.parametrize("mode", ["server", "client"])
def test_windows_main_finds_release_executables(
    mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(benchmark.sys, "platform", "win32")
    monkeypatch.setattr(benchmark.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(benchmark, "build_release_binaries", lambda: tmp_path)
    monkeypatch.setattr(benchmark, "validate_client_paths", lambda *args: {})
    for name in ("zarserver.exe", "zarclient.exe", "zarc.exe"):
        (tmp_path / name).touch()
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(benchmark, "run_server_mode", lambda *args: calls.append(args) or 0)
    monkeypatch.setattr(
        benchmark, "run_client_mode",
        lambda *args: calls.append(args) or [("Download test", 2.0, 1_000_000)],
    )
    options = (
        ["--server-config", "server.json", "--listen-ip", "127.0.0.1", "--listen-port", "1234"]
        if mode == "server"
        else ["--client-config", "client.json", "--connect-ip", "127.0.0.1", "--connect-port", "1234"]
    )
    report = tmp_path / "report.md"
    assert benchmark.main(["--mode", mode, *options, "--report", str(report)]) == 0
    assert calls[0][0] == tmp_path / f"zar{mode}.exe"
    if mode == "client":
        assert calls[0][2] == tmp_path / "zarc.exe"
        assert "## Unshaped client run" in report.read_text(encoding="utf-8")
        assert "| Download test | 2.00 | 1,000,000 | 4.00 |" in report.read_text(encoding="utf-8")
    else:
        assert not report.exists()


def test_windows_main_runs_all_shaped_rates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(benchmark.sys, "platform", "win32")
    monkeypatch.setattr(benchmark.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(benchmark, "build_release_binaries", lambda: tmp_path)
    examples = tmp_path / "examples"
    examples.mkdir()
    binaries = [
        tmp_path / "zarserver.exe",
        tmp_path / "zarclient.exe",
        tmp_path / "zarc.exe",
        examples / "streaming_user.exe",
    ]
    for binary in binaries:
        binary.touch()
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        benchmark, "run_worker",
        lambda *args: calls.append(args) or [("Download test", 2.0, 1_000_000)],
    )

    report = tmp_path / "report.md"
    assert benchmark.main(["--report", str(report)]) == 0
    assert calls == [(rate, *binaries) for rate in benchmark.RATES]
    contents = report.read_text(encoding="utf-8")
    for rate in benchmark.RATES:
        assert f"## {rate} Mbit/s\n\n| Transfer |" in contents
    assert contents.count("| Download test | 2.00 | 1,000,000 | 4.00 |") == 3


def test_linux_report_collects_worker_sections_and_preserves_old_report_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(benchmark.sys, "platform", "linux")
    monkeypatch.setattr(benchmark.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(benchmark, "build_release_binaries", lambda: tmp_path)
    (tmp_path / "examples").mkdir()
    for binary in ("zarserver", "zarclient", "zarc", "examples/streaming_user"):
        (tmp_path / binary).touch()
    report = tmp_path / "report.md"
    report.write_text("previous report", encoding="utf-8")
    rates: list[int] = []

    def run_worker(command: list[str], **kwargs: object) -> None:
        rate = int(command[command.index("--rate") + 1])
        rates.append(rate)
        path = Path(command[command.index("--results-file") + 1])
        path.write_text(
            benchmark.format_report_section(rate, [("Upload | test", 4.0, 1_000_000)]),
            encoding="utf-8",
        )

    monkeypatch.setattr(benchmark.subprocess, "run", run_worker)
    assert benchmark.main(["--report", str(report)]) == 0
    assert rates == [100, 200, 400]
    contents = report.read_text(encoding="utf-8")
    for rate in rates:
        assert f"## {rate} Mbit/s\n\n| Transfer |" in contents
    assert contents.count(r"| Upload \| test | 4.00 | 1,000,000 | 2.00 |") == 3

    def fail_worker(command: list[str], **kwargs: object) -> None:
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(benchmark.subprocess, "run", fail_worker)
    assert benchmark.main(["--report", str(report)]) == 1
    assert report.read_text(encoding="utf-8") == contents


def test_build_displays_status_and_streams_cargo_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commands: list[list[str]] = []

    def run_build(command: list[str], **kwargs: object) -> None:
        commands.append(command)
        assert kwargs == {"cwd": benchmark.ROOT, "check": True}

    monkeypatch.setattr(benchmark.subprocess, "run", run_build)
    monkeypatch.setattr(
        benchmark, "command_result",
        lambda command, *, capture: json.dumps({"target_directory": str(tmp_path)}),
    )
    assert benchmark.build_release_binaries() == tmp_path / "release"
    assert len(commands) == 2
    assert commands[0][:2] == commands[1][:2] == ["cargo", "build"]
    output = capsys.readouterr().out
    assert "Building release binaries" in output
    assert "Building streaming user helper" in output
    assert "Release builds complete" in output


def test_worker_writes_report_section_for_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(benchmark.sys, "platform", "linux")
    monkeypatch.setattr(
        benchmark, "run_worker", lambda *args: [("Download test", 2.0, 1_000_000)]
    )
    section = tmp_path / "section.md"
    report = tmp_path / "report.md"
    assert benchmark.main([
        "--worker", "--rate", "200", "--results-file", str(section),
        "--report", str(report), "--server-binary", "server", "--client-binary", "client",
        "--zarc-binary", "zarc", "--user-helper", "helper",
    ]) == 0
    assert "## 200 Mbit/s\n\n| Transfer |" in section.read_text(encoding="utf-8")
    assert "| Download test | 2.00 | 1,000,000 | 4.00 |" in section.read_text(encoding="utf-8")
    assert not report.exists()


def test_download_command_selects_parts_and_appends(tmp_path: Path) -> None:
    client = tmp_path / "zarclient"
    config = tmp_path / "zarclient.json"
    destination = tmp_path / "linux-4.0.1-parts.zar"

    command = download_command(
        client,
        config,
        "linux-4.0.1.zar",
        destination,
        ("kernel/**", "**/kernel/**"),
        append=True,
    )

    assert command == [
        str(client),
        "--config",
        str(config),
        "download",
        "--namespace",
        "public",
        "--archive",
        "linux-4.0.1.zar",
        "--pattern",
        "kernel/**",
        "--pattern",
        "**/kernel/**",
        "--destination",
        str(destination),
        "--append",
    ]


def test_upload_command_uses_user_namespace_and_unique_operation_id(
    tmp_path: Path,
) -> None:
    client = tmp_path / "zarclient"
    config = tmp_path / "zarclient.json"
    source = tmp_path / "linux-source"

    command = upload_command(
        client,
        config,
        source,
        "benchmark-kernel.zar",
        ("*.c", "*.h"),
    )

    assert command[:10] == [
        str(client),
        "--config",
        str(config),
        "upload",
        "--namespace",
        "user",
        "--source",
        str(source),
        "--archive",
        "benchmark-kernel.zar",
    ]
    operation_index = command.index("--operation-id") + 1
    assert re.fullmatch(r"[0-9a-f]{32}", command[operation_index])
    assert command[-4:] == ["--pattern", "*.c", "--pattern", "*.h"]


@pytest.mark.parametrize(
    ("host", "port", "expected"),
    [
        ("192.0.2.10", 4711, "192.0.2.10:4711"),
        ("2001:db8::1", 4711, "[2001:db8::1]:4711"),
    ],
)
def test_format_endpoint(host: str, port: int, expected: str) -> None:
    assert format_endpoint(host, port) == expected


def test_write_endpoint_config_overrides_only_requested_field(tmp_path: Path) -> None:
    source = tmp_path / "source.json"
    destination = tmp_path / "server.json"
    original = {"bind": "127.0.0.1:1234", "data": "testdata", "users": []}
    source.write_text(json.dumps(original), encoding="utf-8")

    written = write_endpoint_config(
        source,
        destination,
        "bind",
        "192.0.2.10:4711",
    )

    assert written == destination
    assert json.loads(destination.read_text(encoding="utf-8")) == {
        **original,
        "bind": "192.0.2.10:4711",
    }
    assert json.loads(source.read_text(encoding="utf-8")) == original


def test_server_mode_overrides_bind_without_mutating_source_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(benchmark, "ROOT", tmp_path)
    original_config = tmp_path / "server.json"
    original_config.write_text(
        json.dumps({"bind": "127.0.0.1:1234", "data": "testdata"}),
        encoding="utf-8",
    )
    fake_server = tmp_path / "fake-server"
    captured_config: dict[str, object] = {}

    def run_server(command: list[str], **kwargs: object) -> SimpleNamespace:
        assert command[:2] == [str(fake_server), "--config"]
        assert kwargs == {"cwd": tmp_path, "check": False}
        captured_config.update(json.loads(Path(command[2]).read_text(encoding="utf-8")))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(benchmark.subprocess, "run", run_server)

    result = benchmark.run_server_mode(
        fake_server,
        original_config,
        "192.0.2.10",
        4711,
    )

    assert result == 0
    assert captured_config == {
        "bind": "192.0.2.10:4711",
        "data": "testdata",
    }
    assert json.loads(original_config.read_text(encoding="utf-8"))["bind"] == (
        "127.0.0.1:1234"
    )


def test_client_mode_overrides_address_and_preserves_client_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(benchmark, "ROOT", tmp_path)
    source_config = tmp_path / "client.json"
    ca_file = tmp_path / "ca.pem"
    ca_file.touch()
    source_config.write_text(
        json.dumps({"address": "localhost:1234", "username": "user", "tls_ca": str(ca_file)}),
        encoding="utf-8",
    )
    captured: dict[str, object] = {}

    def capture_transfer_suite(
        rate: int | None,
        client_binary: Path,
        config: Path,
        zarc_binary: Path,
        work: Path,
        remote_root: Path | None,
    ) -> None:
        captured["rate"] = rate
        captured["config"] = json.loads(config.read_text(encoding="utf-8"))
        captured["remote_root"] = remote_root

    monkeypatch.setattr(benchmark, "run_transfer_suite", capture_transfer_suite)
    benchmark.run_client_mode(
        tmp_path / "zarclient",
        source_config,
        tmp_path / "zarc",
        "192.0.2.11",
        4712,
    )

    assert captured == {
        "rate": None,
        "config": {"address": "192.0.2.11:4712", "username": "user", "tls_ca": str(ca_file)},
        "remote_root": None,
    }
    assert json.loads(source_config.read_text(encoding="utf-8"))["address"] == (
        "localhost:1234"
    )


def test_client_config_reports_missing_local_files(tmp_path: Path) -> None:
    config = tmp_path / "client.json"
    config.write_text(json.dumps({"tls_ca": str(tmp_path / "missing-ca.pem")}), encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="client config tls_ca file not found"):
        benchmark.validate_client_paths(config)


def test_client_config_overrides_missing_remote_paths(tmp_path: Path) -> None:
    config = tmp_path / "client.json"
    config.write_text(json.dumps({"tls_ca": "/remote/ca", "password_file": "/remote/password"}), encoding="utf-8")
    ca_file = tmp_path / "ca.pem"
    password_file = tmp_path / "password"
    ca_file.touch()
    password_file.touch()
    assert benchmark.validate_client_paths(config, ca_file, password_file) == {
        "tls_ca": str(ca_file.resolve()),
        "password_file": str(password_file.resolve()),
    }


def test_client_mode_writes_local_overrides_to_temporary_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(benchmark, "ROOT", tmp_path)
    config = tmp_path / "client.json"
    original = {"address": "old:1", "tls_ca": "/remote/ca", "password_file": "/remote/password"}
    config.write_text(json.dumps(original), encoding="utf-8")
    ca_file = tmp_path / "ca.pem"
    password_file = tmp_path / "password"
    ca_file.touch()
    password_file.touch()
    observed: list[dict[str, object]] = []

    def capture(rate: object, client: object, effective: Path, *args: object) -> None:
        observed.append(json.loads(effective.read_text(encoding="utf-8")))

    monkeypatch.setattr(benchmark, "run_transfer_suite", capture)
    benchmark.run_client_mode(
        tmp_path / "zarclient", config, tmp_path / "zarc", "127.0.0.1", 8443,
        ca_file, password_file,
    )
    assert observed == [{
        "address": "127.0.0.1:8443",
        "tls_ca": str(ca_file.resolve()),
        "password_file": str(password_file.resolve()),
    }]
    assert json.loads(config.read_text(encoding="utf-8")) == original


@pytest.mark.parametrize(
    "mode_args",
    [
        {
            "mode": "server",
            "server_config": Path("server.json"),
            "listen_ip": "127.0.0.1",
            "listen_port": 4711,
            "client_config": None,
            "connect_ip": None,
            "connect_port": None,
        },
        {
            "mode": "client",
            "server_config": None,
            "listen_ip": None,
            "listen_port": None,
            "client_config": Path("client.json"),
            "connect_ip": "192.0.2.10",
            "connect_port": 4711,
        },
        {
            "mode": None,
            "server_config": None,
            "listen_ip": None,
            "listen_port": None,
            "client_config": None,
            "connect_ip": None,
            "connect_port": None,
        },
    ],
)
def test_mode_arguments_accept_complete_roles_or_default(
    mode_args: dict,
) -> None:
    validate_mode_arguments(
        argparse.Namespace(**mode_args),
        argparse.ArgumentParser(),
    )


@pytest.mark.parametrize(
    ("mode_args", "expected_message"),
    [
        (
            {
                "mode": "server",
                "server_config": None,
                "listen_ip": None,
                "listen_port": None,
                "client_config": None,
                "connect_ip": None,
                "connect_port": None,
            },
            "server mode requires",
        ),
        (
            {
                "mode": "client",
                "server_config": None,
                "listen_ip": None,
                "listen_port": None,
                "client_config": None,
                "connect_ip": "127.0.0.1",
                "connect_port": None,
            },
            "client mode requires",
        ),
    ],
)
def test_mode_requires_config_and_ip_port(
    mode_args: dict,
    expected_message: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = argparse.ArgumentParser()
    with pytest.raises(SystemExit) as error:
        validate_mode_arguments(argparse.Namespace(**mode_args), parser)

    assert error.value.code == 2
    assert expected_message in capsys.readouterr().err
