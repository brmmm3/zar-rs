import argparse
import json
import re
from pathlib import Path

import pytest

import scripts.benchmark_streaming_api as benchmark
from scripts.benchmark_streaming_api import (
    download_command,
    format_endpoint,
    upload_command,
    validate_mode_arguments,
    write_endpoint_config,
)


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
    captured_config = tmp_path / "server-copy.json"
    fake_server = tmp_path / "fake-server"
    fake_server.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "config = json.loads(Path(sys.argv[2]).read_text())\n"
        f"Path({str(captured_config)!r}).write_text(json.dumps(config))\n",
        encoding="utf-8",
    )
    fake_server.chmod(0o755)

    result = benchmark.run_server_mode(
        fake_server,
        original_config,
        "192.0.2.10",
        4711,
    )

    assert result == 0
    assert json.loads(captured_config.read_text(encoding="utf-8")) == {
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
    source_config.write_text(
        json.dumps({"address": "localhost:1234", "username": "user"}),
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
        "config": {"address": "192.0.2.11:4712", "username": "user"},
        "remote_root": None,
    }
    assert json.loads(source_config.read_text(encoding="utf-8"))["address"] == (
        "localhost:1234"
    )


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
