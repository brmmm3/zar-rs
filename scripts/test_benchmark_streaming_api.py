import re
from pathlib import Path

from scripts.benchmark_streaming_api import download_command, upload_command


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
