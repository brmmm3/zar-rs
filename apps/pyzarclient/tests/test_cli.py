import json
import io
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pyzarclient import protocol
from pyzarclient.cli import _capabilities, _metadata_value, create_parser
from pyzarclient.client import Client, Config


class CliTests(unittest.TestCase):
    def test_parser_accepts_download_selection_and_archive_alias(self):
        parser = create_parser()
        download = parser.parse_args(
            [
                "download",
                "--namespace",
                "user",
                "--destination",
                "out.zar",
                "--from",
                "00000001",
                "--password-for",
                "00000001=secret",
            ]
        )
        self.assertEqual(download.from_commit, "00000001")
        self.assertEqual(download.password_for, ["00000001=secret"])

        upload = parser.parse_args(
            [
                "upload-archive",
                "--namespace",
                "public",
                "--source",
                "input",
                "--operation-id",
                "a" * 32,
            ]
        )
        self.assertEqual(upload.command, "upload-archive")

    def test_capabilities_include_requested_transfer_and_encryption_features(self):
        config = Config("server:7443", Path("ca.pem"), "server", "user", retry_count=1)
        download = create_parser().parse_args(
            ["download", "--namespace", "user", "--destination", "out", "--metadata"]
        )
        self.assertEqual(
            _capabilities(download, config),
            [
                "download",
                "block-stream-v1",
                "directory-download-v1",
                "download-metadata-v1",
                "download-resume-v1",
            ],
        )

        upload = create_parser().parse_args(
            [
                "upload",
                "--namespace",
                "user",
                "--source",
                "input",
                "--operation-id",
                "b" * 32,
                "--append",
                "--new-commit-password-file",
                "new-password",
                "--include-metadata",
            ]
        )
        caps = _capabilities(upload, config)
        self.assertIn("encrypted-append-upload-v1", caps)
        self.assertIn("encrypted-metadata-upload-v1", caps)
        self.assertEqual(len(caps), len(set(caps)))

    def test_metadata_values_follow_rust_numeric_inference(self):
        self.assertEqual(_metadata_value("-12"), -12)
        self.assertEqual(_metadata_value("1.25e2"), 125.0)
        self.assertEqual(_metadata_value(str(1 << 63)), float(1 << 63))
        self.assertEqual(_metadata_value("NaN"), "NaN")
        self.assertEqual(_metadata_value("true"), "true")
        self.assertEqual(_metadata_value(" 2 "), " 2 ")

    def test_config_overrides_and_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "client.json"
            path.write_text(
                json.dumps(
                    {
                        "address": "server:7443",
                        "tls_ca": "ca.pem",
                        "tls_server_name": "server",
                        "username": "archive-user",
                        "future_option": True,
                    }
                ),
                encoding="utf-8",
            )
            config = Config.load(path, {"retry_count": 0})
            self.assertEqual(config.retry_count, 0)
            with self.assertRaises(ValueError):
                Config.load(path, {"retry_count": 9})

    def test_reconnect_password_is_copied_and_cleared_independently(self):
        class FakeSocket:
            def settimeout(self, _timeout):
                pass

            def makefile(self, *_args, **_kwargs):
                return tempfile.TemporaryFile(mode="w+b")

            def close(self):
                pass

        class FakeContext:
            def load_verify_locations(self, **_kwargs):
                pass

            def wrap_socket(self, _raw, **_kwargs):
                return FakeSocket()

        config = Config("server:7443", Path("ca.pem"), "server", "user")
        secret = bytearray(b"login")
        with patch("pyzarclient.client.ssl.SSLContext", return_value=FakeContext()):
            with patch(
                "pyzarclient.client.socket.create_connection",
                return_value=FakeSocket(),
            ):
                with patch.object(Client, "_authenticate"):
                    client = Client.connect_with_password(config, secret)
        self.assertIsNot(client.password, secret)
        client.close()
        self.assertEqual(secret, b"login")

    def test_password_exchange_sends_manifest_ordered_secret_frames(self):
        response_stream = io.BytesIO()
        for result in ({"send_passwords": True}, {"status": "ok"}):
            protocol.write_message(
                response_stream,
                {"version": 1, "id": 2, "result": result, "error": None},
            )

        class Duplex:
            def __init__(self, responses):
                self.responses = io.BytesIO(responses)
                self.writes = bytearray()

            def read(self, size):
                return self.responses.read(size)

            def write(self, value):
                self.writes.extend(value)
                return len(value)

            def flush(self):
                pass

            def close(self):
                pass

        class FakeSocket:
            def __init__(self, stream):
                self.stream = stream

            def makefile(self, *_args, **_kwargs):
                return self.stream

            def close(self):
                pass

        stream = Duplex(response_stream.getvalue())
        config = Config("server:7443", Path("ca.pem"), "server", "user")
        client = Client(config, bytearray(b"login"), FakeSocket(stream))
        default = bytearray(b"default")
        commit = bytearray(b"commit")
        new = bytearray(b"new")
        result = client.request(
            "update-metadata-encrypted",
            {"passwords": {"default": True, "commits": ["00000001"]}},
            passwords=(default, [("00000001", commit)]),
            new_password=new,
        )
        self.assertEqual(result, {"status": "ok"})
        output = io.BytesIO(stream.writes)
        request = protocol.read_message(output)
        self.assertEqual(request["operation"], "update-metadata-encrypted")
        secrets = []
        for _ in range(3):
            size = struct.unpack("!I", protocol.read_exact(output, 4))[0]
            secrets.append(protocol.read_exact(output, size))
        self.assertEqual(secrets, [b"default", b"commit", b"new"])
        client.close()


if __name__ == "__main__":
    unittest.main()
