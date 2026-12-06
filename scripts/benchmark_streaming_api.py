#!/usr/bin/env python3
"""Benchmark zarserver/zarclient transfers at 100, 200, and 400 Mbit/s.

The default mode runs both endpoints locally with bandwidth shaping. Optional
server/client modes use supplied JSON configs and run independently; client
mode runs once without traffic shaping.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RATES = (100, 200, 400)
MAX_TRANSFER_BYTES = 2 * 1024 * 1024 * 1024
LINUX_4_PARTS = (
    ("Documentation", ("Documentation/**", "**/Documentation/**")),
    ("include", ("include/**", "**/include/**")),
    ("kernel", ("kernel/**", "**/kernel/**")),
    ("mm", ("mm/**", "**/mm/**")),
)
UPLOAD_PATTERNS = ("*.c", "*.h", "**/*.c", "**/*.h")


def command_result(command: list[str], *, capture: bool = False) -> str:
    result = subprocess.run(
        command,
        cwd=ROOT,
        check=False,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode:
        detail = (result.stderr or "").strip()
        raise RuntimeError(
            f"Command failed with exit code {result.returncode}: "
            f"{' '.join(command)}{': ' + detail if detail else ''}"
        )
    return result.stdout.strip() if capture else ""


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def wait_for_server(process: subprocess.Popen[bytes], port: int, log_path: Path) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log = log_path.read_text(encoding="utf-8", errors="replace").strip()
            raise RuntimeError(f"zarserver exited during startup: {log}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError("zarserver did not start listening within 30 seconds")


def stop_server(process: subprocess.Popen[bytes] | None) -> None:
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def client_command(client: Path, config: Path, *arguments: str) -> list[str]:
    return [str(client), "--config", str(config), *arguments]


def download_command(
    client: Path,
    config: Path,
    archive: str,
    destination: Path,
    patterns: tuple[str, ...] = (),
    append: bool = False,
) -> list[str]:
    command = client_command(
        client,
        config,
        "download",
        "--namespace",
        "public",
        "--archive",
        archive,
    )
    for pattern in patterns:
        command.extend(("--pattern", pattern))
    command.extend(("--destination", str(destination)))
    if append:
        command.append("--append")
    return command


def upload_command(
    client: Path,
    config: Path,
    source: Path,
    archive: str,
    patterns: tuple[str, ...] = (),
) -> list[str]:
    command = client_command(
        client,
        config,
        "upload",
        "--namespace",
        "user",
        "--source",
        str(source),
        "--archive",
        archive,
        "--operation-id",
        secrets.token_hex(16),
    )
    for pattern in patterns:
        command.extend(("--pattern", pattern))
    return command


def measure(
    label: str,
    command: list[str],
    output: Path,
    previous_size: int = 0,
    transferred_bytes: int | None = None,
) -> tuple[float, int]:
    print(f"  {label} ...", flush=True)
    started = time.monotonic()
    command_result(command)
    elapsed = time.monotonic() - started
    if transferred_bytes is not None:
        transferred = transferred_bytes
    else:
        if not output.is_file():
            raise RuntimeError(f"Transfer did not produce its expected output: {output}")
        transferred = output.stat().st_size - previous_size
    if transferred <= 0:
        raise RuntimeError(f"Transfer produced no new archive data: {label}")
    speed = transferred * 8 / elapsed / 1_000_000
    print(
        f"    {transferred:,} archive bytes in {elapsed:.2f} s "
        f"({speed:.2f} Mbit/s)",
        flush=True,
    )
    return elapsed, transferred


def server_credentials(
    directory: Path, user_helper: Path
) -> tuple[Path, Path, Path, str]:
    ca_certificate = directory / "ca-cert.pem"
    ca_key = directory / "ca-key.pem"
    certificate = directory / "server-cert.pem"
    key = directory / "server-key.pem"
    request = directory / "server.csr"
    extensions = directory / "server-extensions.cnf"
    command_result(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-sha256",
            "-nodes",
            "-days",
            "1",
            "-keyout",
            str(ca_key),
            "-out",
            str(ca_certificate),
            "-subj",
            "/CN=ZAR benchmark CA",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
        ]
    )
    command_result(
        [
            "openssl",
            "req",
            "-new",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(request),
            "-subj",
            "/CN=localhost",
        ]
    )
    extensions.write_text(
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectAltName=DNS:localhost,IP:127.0.0.1\n",
        encoding="ascii",
    )
    command_result(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            str(request),
            "-CA",
            str(ca_certificate),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-out",
            str(certificate),
            "-days",
            "1",
            "-sha256",
            "-extfile",
            str(extensions),
        ]
    )
    password_file = directory / "login-password"
    password_file.write_bytes(secrets.token_bytes(32))
    password_file.chmod(0o600)
    record = command_result(
        [str(user_helper), "user", str(password_file)],
        capture=True,
    )
    username, separator, password_hash = record.partition(":")
    if username != "user" or not separator or not password_hash:
        raise RuntimeError("streaming_user returned an invalid user record")
    return certificate, key, ca_certificate, password_hash


def format_endpoint(host: str, port: int) -> str:
    address = ipaddress.ip_address(host)
    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    formatted_host = f"[{address}]" if address.version == 6 else str(address)
    return f"{formatted_host}:{port}"


def write_endpoint_config(
    source: Path,
    destination: Path,
    field: str,
    endpoint: str,
) -> Path:
    config = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError(f"{source} must contain a JSON object")
    config[field] = endpoint
    destination.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return destination


def run_server_mode(
    server_binary: Path,
    server_config: Path,
    listen_ip: str,
    listen_port: int,
) -> int:
    endpoint = format_endpoint(listen_ip, listen_port)
    temp_root = ROOT / "tmpdata"
    temp_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="streaming-server-", dir=temp_root) as tmp:
        config = write_endpoint_config(
            server_config,
            Path(tmp) / "zarserver.json",
            "bind",
            endpoint,
        )
        print(f"Starting zarserver on {endpoint} (Ctrl+C to stop)", flush=True)
        try:
            return subprocess.run(
                [str(server_binary), "--config", str(config)],
                cwd=ROOT,
                check=False,
            ).returncode
        except KeyboardInterrupt:
            return 130


def create_upload_size_estimate(
    zarc_binary: Path,
    source: Path,
    destination: Path,
) -> int:
    command = [str(zarc_binary), "create", "--no-config", "--no-progress"]
    for pattern in UPLOAD_PATTERNS:
        command.extend(("--include-file", pattern))
    command.extend((str(destination), str(source)))
    command_result(command)
    return destination.stat().st_size


def run_transfer_suite(
    rate: int | None,
    client_binary: Path,
    client_config: Path,
    zarc_binary: Path,
    work: Path,
    remote_root: Path | None,
) -> None:
    results: list[tuple[str, float, int]] = []

    def record(
        label: str,
        command: list[str],
        output: Path,
        previous_size: int = 0,
        transferred_bytes: int | None = None,
    ) -> None:
        elapsed, transferred = measure(
            label,
            command,
            output,
            previous_size,
            transferred_bytes,
        )
        results.append((label, elapsed, transferred))

    linux_6_archive = work / "linux-6.1.1.zar"
    record(
        "Download linux-6.1.1",
        download_command(
            client_binary,
            client_config,
            "linux-6.1.1.zar",
            linux_6_archive,
        ),
        linux_6_archive,
    )

    history_archive = work / "archive_with_history.zar"
    record(
        "Download archive_with_history",
        download_command(
            client_binary,
            client_config,
            "archive_with_history.zar",
            history_archive,
        ),
        history_archive,
    )

    linux_4_parts = work / "linux-4.0.1-parts.zar"
    for index, (part, patterns) in enumerate(LINUX_4_PARTS):
        previous_size = linux_4_parts.stat().st_size if linux_4_parts.exists() else 0
        record(
            f"Download linux-4.0.1 part: {part}",
            download_command(
                client_binary,
                client_config,
                "linux-4.0.1.zar",
                linux_4_parts,
                patterns,
                append=index > 0,
            ),
            linux_4_parts,
            previous_size,
        )

    linux_6_tree = work / "linux-6.1.1-source"
    command_result(
        [
            str(zarc_binary),
            "extract",
            "--no-config",
            "--no-progress",
            "--collision",
            "rename",
            "--symlinks",
            str(linux_6_archive),
            "--output",
            str(linux_6_tree),
        ]
    )
    suffix = "client" if rate is None else str(rate)
    filtered_upload = f"benchmark-linux-6.1.1-c-h-{suffix}.zar"
    if remote_root is None:
        upload_measure = work / "linux-6.1.1-c-h-measure.zar"
        upload_size = create_upload_size_estimate(
            zarc_binary,
            linux_6_tree,
            upload_measure,
        )
    else:
        upload_measure = remote_root / filtered_upload
        upload_size = None
    record(
        "Upload linux-6.1.1 C/H files",
        upload_command(
            client_binary,
            client_config,
            linux_6_tree,
            filtered_upload,
            UPLOAD_PATTERNS,
        ),
        upload_measure,
        transferred_bytes=upload_size,
    )

    linux_4_source = work / "linux-4.0.1.zar"
    shutil.copyfile(ROOT / "testdata" / "linux-4.0.1.zar", linux_4_source)
    linux_4_upload = f"benchmark-linux-4.0.1-{suffix}.zar"
    record(
        "Upload linux-4.0.1",
        upload_command(
            client_binary,
            client_config,
            linux_4_source,
            linux_4_upload,
        ),
        linux_4_source if remote_root is None else remote_root / linux_4_upload,
        transferred_bytes=linux_4_source.stat().st_size if remote_root is None else None,
    )

    result_label = (
        "unshaped client run" if rate is None else f"{rate} Mbit/s"
    )
    print(f"\nResults for {result_label}:")
    print(f"{'Transfer':42} {'Seconds':>10} {'Archive bytes':>15} {'Mbit/s':>10}")
    for label, elapsed, transferred in results:
        print(
            f"{label:42} {elapsed:10.2f} {transferred:15,} "
            f"{transferred * 8 / elapsed / 1_000_000:10.2f}"
        )


def run_client_mode(
    client_binary: Path,
    client_config: Path,
    zarc_binary: Path,
    connect_ip: str,
    connect_port: int,
) -> None:
    endpoint = format_endpoint(connect_ip, connect_port)
    tmpdata_root = ROOT / "tmpdata"
    tmpdata_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="streaming-client-", dir=tmpdata_root) as tmp:
        work = Path(tmp)
        config = write_endpoint_config(
            client_config,
            work / "zarclient.json",
            "address",
            endpoint,
        )
        print(f"\nBenchmark client: {endpoint} (no tc shaping)", flush=True)
        run_transfer_suite(
            None,
            client_binary,
            config,
            zarc_binary,
            work,
            None,
        )


def run_worker(
    rate: int,
    server_binary: Path,
    client_binary: Path,
    zarc_binary: Path,
    user_helper: Path,
) -> None:
    if rate not in RATES:
        raise ValueError(f"unsupported bandwidth rate: {rate}")
    for binary in (server_binary, client_binary, zarc_binary, user_helper):
        if not binary.is_file():
            raise FileNotFoundError(f"Release binary not found: {binary}")

    command_result(["ip", "link", "set", "lo", "up"])
    command_result(
        [
            "tc",
            "qdisc",
            "add",
            "dev",
            "lo",
            "root",
            "tbf",
            "rate",
            f"{rate}mbit",
            "burst",
            "256kb",
            "latency",
            "400ms",
        ]
    )
    print(f"\nBenchmark: localhost, {rate} Mbit/s", flush=True)

    tmpdata_root = ROOT / "tmpdata"
    userdata_root = ROOT / "userdata"
    tmpdata_root.mkdir(exist_ok=True)
    userdata_root.mkdir(exist_ok=True)
    with (
        tempfile.TemporaryDirectory(prefix=f"streaming-{rate}-", dir=tmpdata_root) as tmp,
        tempfile.TemporaryDirectory(prefix=f"streaming-{rate}-", dir=userdata_root) as user_data,
    ):
        work = Path(tmp)
        user_data_path = Path(user_data)
        port = free_port()
        certificate, key, ca_certificate, password_hash = server_credentials(
            work, user_helper
        )
        server_config = work / "zarserver.json"
        server_config.write_text(
            json.dumps(
                {
                    "name": f"streaming benchmark {rate} Mbit/s",
                    "bind": f"127.0.0.1:{port}",
                    "tls_cert": str(certificate),
                    "tls_key": str(key),
                    "data": str(ROOT / "testdata"),
                    "user_data": str(user_data_path),
                    "users": [
                        {
                            "username": "user",
                            "password_hash": password_hash,
                            "permissions": {
                                "list": True,
                                "read": True,
                                "write": True,
                                "read-metadata": True,
                                "write-metadata": True,
                            },
                        }
                    ],
                    "timeout_seconds": 3600,
                    "login_attempts": 64,
                    "login_interval_seconds": 3600,
                    "max_transfer_bytes": MAX_TRANSFER_BYTES,
                }
            ),
            encoding="utf-8",
        )
        client_config = work / "zarclient.json"
        client_config.write_text(
            json.dumps(
                {
                    "address": f"127.0.0.1:{port}",
                    "tls_ca": str(ca_certificate),
                    "tls_server_name": "localhost",
                    "username": "user",
                    "password_file": str(work / "login-password"),
                    "timeout_seconds": 3600,
                    "max_transfer_bytes": MAX_TRANSFER_BYTES,
                }
            ),
            encoding="utf-8",
        )

        server_log = work / "zarserver.stderr"
        process: subprocess.Popen[bytes] | None = None
        log_stream = server_log.open("wb")
        try:
            process = subprocess.Popen(
                [str(server_binary), "--config", str(server_config)],
                cwd=ROOT,
                stdout=subprocess.DEVNULL,
                stderr=log_stream,
            )
            wait_for_server(process, port, server_log)
            run_transfer_suite(
                rate,
                client_binary,
                client_config,
                zarc_binary,
                work,
                user_data_path / "user_user",
            )
        finally:
            stop_server(process)
            log_stream.close()
            if process is not None and process.returncode not in (0, -15):
                details = server_log.read_text(encoding="utf-8", errors="replace").strip()
                if details:
                    print(f"zarserver log:\n{details}", file=sys.stderr)

def build_release_binaries() -> Path:
    command_result(
        [
            "cargo",
            "build",
            "--release",
            "--locked",
            "-p",
            "zarserver",
            "-p",
            "zarclient",
            "-p",
            "zarlib-cli",
            "--bins",
        ]
    )
    command_result(
        [
            "cargo",
            "build",
            "--release",
            "--locked",
            "-p",
            "zarlib",
            "--example",
            "streaming_user",
        ]
    )
    metadata = command_result(
        [
            "cargo",
            "metadata",
            "--locked",
            "--no-deps",
            "--format-version",
            "1",
        ],
        capture=True,
    )
    return Path(json.loads(metadata)["target_directory"]) / "release"


def validate_mode_arguments(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    server_options = (args.server_config, args.listen_ip, args.listen_port)
    client_options = (args.client_config, args.connect_ip, args.connect_port)
    if args.mode is None:
        if any(value is not None for value in (*server_options, *client_options)):
            parser.error("mode-specific config and endpoint options require --mode")
        return
    if args.mode == "server":
        if any(value is not None for value in client_options):
            parser.error("--client-config and --connect-* are only valid in client mode")
        if args.server_config is None or args.listen_ip is None or args.listen_port is None:
            parser.error("server mode requires --server-config, --listen-ip, and --listen-port")
        try:
            format_endpoint(args.listen_ip, args.listen_port)
        except ValueError as error:
            parser.error(str(error))
    else:
        if any(value is not None for value in server_options):
            parser.error("--server-config and --listen-* are only valid in server mode")
        if args.client_config is None or args.connect_ip is None or args.connect_port is None:
            parser.error("client mode requires --client-config, --connect-ip, and --connect-port")
        try:
            format_endpoint(args.connect_ip, args.connect_port)
        except ValueError as error:
            parser.error(str(error))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Server/client mode overrides only the config endpoint field "
            "(bind/address); TLS, authentication, and transfer limits remain "
            "from the supplied JSON config."
        ),
    )
    parser.add_argument(
        "--mode",
        choices=("server", "client"),
        help="run only the server or client; omit for the existing localhost benchmark",
    )
    parser.add_argument("--server-config", type=Path, help="zarserver JSON config for server mode")
    parser.add_argument("--client-config", type=Path, help="zarclient JSON config for client mode")
    parser.add_argument("--listen-ip", help="IP address for server mode")
    parser.add_argument("--listen-port", type=int, help="port for server mode")
    parser.add_argument("--connect-ip", help="IP address for client mode")
    parser.add_argument("--connect-port", type=int, help="port for client mode")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--rate", type=int, choices=RATES, help=argparse.SUPPRESS)
    parser.add_argument("--server-binary", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--client-binary", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--zarc-binary", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--user-helper", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.worker:
            if sys.platform != "linux":
                raise RuntimeError("this benchmark requires Linux network namespaces")
            if not all(
                (
                    args.rate,
                    args.server_binary,
                    args.client_binary,
                    args.zarc_binary,
                    args.user_helper,
                )
            ):
                parser.error("internal worker is missing required arguments")
            run_worker(
                args.rate,
                args.server_binary.resolve(),
                args.client_binary.resolve(),
                args.zarc_binary.resolve(),
                args.user_helper.resolve(),
            )
            return 0

        validate_mode_arguments(args, parser)
        if args.mode is not None:
            if shutil.which("cargo") is None:
                raise RuntimeError("required command not found: cargo")
            target = build_release_binaries()
            if args.mode == "server":
                server_binary = target / "zarserver"
                if not server_binary.is_file():
                    raise FileNotFoundError(f"release binary not found: {server_binary}")
                assert args.server_config is not None
                assert args.listen_ip is not None
                assert args.listen_port is not None
                return run_server_mode(
                    server_binary,
                    args.server_config,
                    args.listen_ip,
                    args.listen_port,
                )
            client_binary = target / "zarclient"
            zarc_binary = target / "zarc"
            for binary in (client_binary, zarc_binary):
                if not binary.is_file():
                    raise FileNotFoundError(f"release binary not found: {binary}")
            assert args.client_config is not None
            assert args.connect_ip is not None
            assert args.connect_port is not None
            run_client_mode(
                client_binary,
                args.client_config,
                zarc_binary,
                args.connect_ip,
                args.connect_port,
            )
            return 0

        if sys.platform != "linux":
            raise RuntimeError("this benchmark requires Linux network namespaces")
        for tool in ("cargo", "unshare", "ip", "tc", "openssl"):
            if shutil.which(tool) is None:
                raise RuntimeError(f"required command not found: {tool}")
        target = build_release_binaries()
        binaries = {
            "server": target / "zarserver",
            "client": target / "zarclient",
            "zarc": target / "zarc",
            "user_helper": target / "examples" / "streaming_user",
        }
        missing = [path for path in binaries.values() if not path.is_file()]
        if missing:
            raise FileNotFoundError(f"release build did not produce: {missing[0]}")

        for rate in RATES:
            command_result(
                [
                    "unshare",
                    "--user",
                    "--map-root-user",
                    "--net",
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--worker",
                    "--rate",
                    str(rate),
                    "--server-binary",
                    str(binaries["server"]),
                    "--client-binary",
                    str(binaries["client"]),
                    "--zarc-binary",
                    str(binaries["zarc"]),
                    "--user-helper",
                    str(binaries["user_helper"]),
                ]
            )
        return 0
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
        TimeoutError,
    ) as error:
        print(f"Streaming API benchmark failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
