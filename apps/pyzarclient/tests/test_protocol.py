import io
import json
import struct
import unittest

from pyzarclient import protocol


class ShortReadStream:
    def __init__(self, value: bytes):
        self.stream = io.BytesIO(value)

    def read(self, size: int) -> bytes:
        return self.stream.read(min(size, 2))


class ShortWriteStream:
    def __init__(self):
        self.data = bytearray()

    def write(self, value: bytes) -> int:
        count = min(len(value), 3)
        self.data.extend(value[:count])
        return count

    def flush(self) -> None:
        pass


class ProtocolTests(unittest.TestCase):
    def test_reads_framed_messages_across_short_reads(self):
        payload = json.dumps({"version": 1, "id": 2}).encode()
        framed = struct.pack("!I", len(payload)) + payload
        self.assertEqual(protocol.read_message(ShortReadStream(framed)), {"version": 1, "id": 2})

    def test_writes_framed_messages_across_short_writes(self):
        output = ShortWriteStream()
        protocol.write_message(output, {"version": 1, "id": 2})
        self.assertEqual(protocol.read_message(io.BytesIO(output.data)), {"version": 1, "id": 2})

    def test_secret_frame_preserves_bytes_and_checks_bounds(self):
        output = ShortWriteStream()
        protocol.write_secret(output, bytearray(b"\x00secret"))
        self.assertEqual(bytes(output.data), struct.pack("!I", 7) + b"\x00secret")
        with self.assertRaises(ValueError):
            protocol.write_secret(io.BytesIO(), b"")

    def test_rejects_oversized_and_truncated_frames(self):
        with self.assertRaises(ValueError):
            protocol.read_message(io.BytesIO(struct.pack("!I", protocol.MAX_MESSAGE + 1)))
        with self.assertRaises(EOFError):
            protocol.read_message(io.BytesIO(b"\x00\x00"))


if __name__ == "__main__":
    unittest.main()
