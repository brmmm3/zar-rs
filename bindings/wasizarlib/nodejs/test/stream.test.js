import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { closeSync, fstatSync, openSync, readSync, writeSync } from "node:fs";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { createWasizarlib } from "../index.js";

function seekableFile(fd) {
  let position = 0;
  return {
    read(max) {
      assert.ok(max <= 65536);
      const buffer = Buffer.alloc(max);
      const count = readSync(fd, buffer, 0, max, position);
      position += count;
      return buffer.subarray(0, count);
    },
    write(bytes) {
      assert.ok(bytes.length <= 65536);
      const count = writeSync(fd, bytes, 0, Math.min(bytes.length, 8191), position);
      position += count;
      return count;
    },
    seek({ tag, val }) {
      const base = tag === "start" ? 0n : tag === "current" ? BigInt(position) : BigInt(fstatSync(fd).size);
      const next = base + val;
      if (next < 0n || next > BigInt(Number.MAX_SAFE_INTEGER)) throw new Error("invalid seek");
      position = Number(next);
      return next;
    },
  };
}

test("bounded reader inspection enforces limits and reports stream errors", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-bounded-"));
  const fd = openSync(path.join(directory, "stream.zar"), "w+");
  try {
    const zar = await createWasizarlib();
    const archive = seekableFile(fd);
    let done = false;
    zar.createFromStreams(archive, [{ path: "file", reader: {
      read() { if (done) return Buffer.alloc(0); done = true; return Buffer.from("hello"); },
    } }]);
    const limits = {
      max_archive_bytes: 1000000, max_commits: 20, max_total_header_size: 1000000,
      max_frame_payload_size: 1000000, max_uncompressed_block_size: 1000000,
      max_blocks: 100, max_logical_header_size: 1000000, max_memory_kib: 0,
      max_iterations: 0, max_parallelism: 0, max_total_kib_iterations: 0,
    };
    assert.equal(zar.inspectArchiveStream(archive, "list", { limits })[0].path, "file");
    assert.deepEqual(zar.inspectArchiveStream(archive, "commit_ids", { limits }), ["00000001"]);
    let advanced = 0n;
    zar.inspectArchiveStream(archive, "list", { limits }, {
      onProgress(kind, _message, value) { if (kind === "advance") advanced += value; },
    });
    assert.ok(advanced > 0n);
    assert.throws(() => zar.inspectArchiveStream(archive, "list", { limits }, {
      isCancelled: () => true,
    }), /cancel/);
    advanced = 0n;
    assert.throws(() => zar.inspectArchiveStream(archive, "list", { limits }, {
      onProgress(kind, _message, value) { if (kind === "advance") advanced += value; },
      isCancelled: () => advanced > 0n,
    }), /cancel/);
    assert.ok(advanced > 0n);
    assert.throws(() => zar.inspectArchiveStream(archive, "list", { limits }, {
      confirmOverwrite: () => "yes",
    }), /overwrite/);
    const marker = new Error("progress failed");
    assert.throws(() => zar.inspectArchiveStream(archive, "list", { limits }, {
      onProgress() { throw marker; },
    }), (error) => error === marker);
    const extracted = zar.inspectArchiveStream(archive, "extract", { limits, max_total_size: 5 });
    assert.equal(Buffer.from(extracted.file).toString(), "hello");
    const target_bytes = [...await readFile(path.join(directory, "stream.zar"))];
    const result = zar.inspectArchiveStream(archive, "materialize", { limits, target_bytes });
    const entries = JSON.parse(zar.execute("list_archive_bytes", JSON.stringify({ limits, archive_bytes: result })));
    assert.equal(entries[0].path, "file");
    assert.throws(() => zar.inspectArchiveStream(archive, "extract", { limits, max_total_size: 4 }), /limit/);
    assert.throws(() => zar.inspectArchiveStream({
      seek() { throw new Error("seek failed"); }, read() { return Buffer.alloc(0); },
    }, "list", { limits }), /seek failed/);
  } finally {
    closeSync(fd);
    await rm(directory, { recursive: true, force: true });
  }
});

test("stream creation includes special entries and metadata", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-stream-entries-"));
  const fd = openSync(path.join(directory, "stream.zar"), "w+");
  try {
    const zar = await createWasizarlib({ preopens: { "/data": directory } });
    zar.createFromStreams(seekableFile(fd), [], {
      directories: ["empty"],
      entries: [
        { type: "symlink", path: "link", target: "empty" },
        { type: "named_pipe", path: "pipe" },
        { type: "character_device", path: "char", major: 1, minor: 2 },
        { type: "block_device", path: "block", major: 3, minor: 4 },
      ],
      entry_metadata: [{ path: "empty", platform: "unix", permissions: 448, modified_unix_millis: 42 }],
    });
    const entries = JSON.parse(zar.execute("list_archive", JSON.stringify({
      archive: "/data/stream.zar", details: true,
    })));
    assert.deepEqual(new Set(entries.map((entry) => entry.path)),
      new Set(["empty", "link", "pipe", "char", "block"]));
    const empty = entries.find((entry) => entry.path === "empty");
    assert.equal(empty.details.permissions, 448);
    assert.equal(empty.details.modified_unix_millis, 42);
    assert.throws(() => zar.createFromStreams(seekableFile(fd), [], {
      entry_metadata: [{ path: "empty", platform: "unix", modified_unix_millis: NaN }],
    }), /safe integer/);
  } finally {
    closeSync(fd);
    await rm(directory, { recursive: true, force: true });
  }
});

test("stream creation and extraction accept binary passwords", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-stream-password-"));
  const fd = openSync(path.join(directory, "stream.zar"), "w+");
  try {
    const zar = await createWasizarlib();
    const archive = seekableFile(fd);
    const password = Buffer.from([255, 0, 128]);
    let done = false;
    zar.createFromStreams(archive, [{ path: "file", reader: {
      read() { if (done) return Buffer.alloc(0); done = true; return Buffer.from("hello"); },
    } }], { password });
    const output = [];
    assert.equal(zar.extractToStream(archive, "file", {
      write(bytes) { output.push(Buffer.from(bytes)); return bytes.length; },
    }, { passwords: { "00000001": password } }), 5n);
    assert.equal(Buffer.concat(output).toString(), "hello");
    const limits = {
      max_archive_bytes: 1000000, max_commits: 20, max_total_header_size: 1000000,
      max_frame_payload_size: 1000000, max_uncompressed_block_size: 1000000,
      max_blocks: 100, max_logical_header_size: 1000000, max_memory_kib: 1000000,
      max_iterations: 100, max_parallelism: 100, max_total_kib_iterations: 10000000,
    };
    assert.equal(zar.inspectArchiveStream(archive, "list", { limits, password })[0].path, "file");
    assert.throws(() => zar.extractToStream(archive, "file", { write: () => 0 },
      { password: Buffer.from([255, 0]) }));
  } finally {
    closeSync(fd);
    await rm(directory, { recursive: true, force: true });
  }
});

test("bounded streams round-trip encrypted data and propagate host errors", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-stream-"));
  const fd = openSync(path.join(directory, "stream.zar"), "w+");
  try {
    const zar = await createWasizarlib({ preopens: { "/data": directory } });
    const archive = seekableFile(fd);
    let remaining = 1_000_123;
    let reads = 0;
    const expected = createHash("sha256");
    const reader = {
      read(max) {
        assert.ok(max <= 65536);
        reads++;
        const bytes = Buffer.alloc(Math.min(max, remaining, 7001), 0x5a);
        remaining -= bytes.length;
        expected.update(bytes);
        return bytes;
      },
    };
    zar.createFromStreams(archive, [{ path: "nested/file.bin", reader }], {
      encoding_options: { block_size: 65536, compression_level: 1 },
      password: "secret", encryption_scope: "header-and-data",
    });
    assert.ok(reads > 100);
    const actual = createHash("sha256");
    let written = 0;
    const output = {
      write(bytes) {
        assert.ok(bytes.length <= 65536);
        const part = bytes.subarray(0, 4093);
        actual.update(part);
        written += part.length;
        return part.length;
      },
    };
    assert.throws(() => zar.extractToStream(archive, "nested/file.bin", output, { password: "wrong" }));
    assert.equal(zar.extractToStream(archive, "nested/file.bin", output, {
      passwords: { "00000001": "secret" }, to: "00000001",
    }), 1_000_123n);
    assert.equal(written, 1_000_123);
    assert.equal(actual.digest("hex"), expected.digest("hex"));
    assert.throws(() => zar.extractToStream(archive, "missing", output, { password: "secret" }));
    assert.throws(() => zar.extractToStream(archive, "nested/file.bin", {
      write() { throw new Error("sink failed"); },
    }, { password: "secret" }), /sink failed/);
    const saved = Buffer.alloc(1);
    readSync(fd, saved, 0, 1, 30);
    writeSync(fd, Buffer.from([saved[0] ^ 1]), 0, 1, 30);
    assert.throws(() => zar.extractToStream(archive, "nested/file.bin", {
      write(bytes) { return bytes.length; },
    }, { password: "secret" }));
    writeSync(fd, saved, 0, 1, 30);
    assert.throws(() => zar.createFromStreams(archive, [], {}), /empty/);
  } finally {
    closeSync(fd);
    await rm(directory, { recursive: true, force: true });
  }
});

test("input failures, invalid host results and commit selection are surfaced", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-stream-errors-"));
  const fd = openSync(path.join(directory, "stream.zar"), "w+");
  try {
    const zar = await createWasizarlib({ preopens: { "/data": directory } });
    const archive = seekableFile(fd);
    assert.throws(() => zar.createFromStreams(archive, [
      { path: "dup", reader: { read: () => Buffer.alloc(0) } },
      { path: "dup", reader: { read: () => Buffer.alloc(0) } },
    ]), /duplicate/);
    assert.throws(() => zar.createFromStreams(archive, [], {
      encoding_options: { block_size: 0 },
    }), /block size/);
    assert.throws(() => zar.createFromStreams({ seek() { throw new Error("seek failed"); } }, []), /seek failed/);
    assert.throws(() => zar.createFromStreams(archive, [{
      path: "a", reader: { read() { throw new Error("source failed"); } },
    }]), /source failed/);
    for (const [name, read, message] of [
      ["oversized", (max) => Buffer.alloc(max + 1), /invalid synchronous read/],
      ["reentrant", () => zar.execute("check_archive", "{}"), /cannot be reentered/],
    ]) {
      const badFd = openSync(path.join(directory, name), "w+");
      try {
        assert.throws(() => zar.createFromStreams(seekableFile(badFd), [
          { path: "a", reader: { read } },
        ]), message);
      } finally {
        closeSync(badFd);
      }
    }
    // The failed destination is partial: use a fresh archive for the next operation.
    const freshFd = openSync(path.join(directory, "fresh.zar"), "w+");
    try {
      const fresh = seekableFile(freshFd);
      let once = false;
      zar.createFromStreams(fresh, [{ path: "first", reader: {
        read() { if (once) return Buffer.alloc(0); once = true; return Buffer.from("one"); },
      } }]);
      await writeFile(path.join(directory, "second"), "two");
      zar.execute("add_archive", JSON.stringify({ archive: "/data/fresh.zar", paths: ["/data/second"] }));
      const entries = JSON.parse(zar.execute("list_archive", JSON.stringify({ archive: "/data/fresh.zar" })));
      const secondPath = entries.find((entry) => entry.path.endsWith("second")).path;
      const updatedFd = openSync(path.join(directory, "fresh.zar"), "r");
      try {
        const updated = seekableFile(updatedFd);
        const parts = [];
        const sink = { write(bytes) { parts.push(Buffer.from(bytes)); return bytes.length; } };
        assert.throws(() => zar.extractToStream(updated, secondPath, sink, { to: "00000001" }));
        assert.equal(zar.extractToStream(updated, secondPath, sink, { to: "00000002" }), 3n);
        assert.equal(Buffer.concat(parts).toString(), "two");
        assert.throws(() => zar.extractToStream(updated, "first", { write: () => Promise.resolve(1) }), /invalid synchronous write/);
        assert.throws(() => zar.extractToStream(updated, "first", { write: () => 0 }), /failed to write whole buffer/);
      } finally {
        closeSync(updatedFd);
      }
    } finally {
      closeSync(freshFd);
    }
  } finally {
    closeSync(fd);
    await rm(directory, { recursive: true, force: true });
  }
});

function memoryTransport(initial = Buffer.alloc(0)) {
  let data = Buffer.from(initial);
  let position = 0;
  return {
    read(max) {
      const part = data.subarray(position, position + Math.min(max, 97));
      position += part.length;
      return part;
    },
    write(bytes) {
      const part = bytes.subarray(0, 113);
      data = Buffer.concat([data, part]);
      return part.length;
    },
    flush() {},
    bytes() { return data; },
  };
}

test("compressed streams support partial I/O, block checkpoints, and resume", async () => {
  const zar = await createWasizarlib();
  const transport = memoryTransport();
  const writer = zar.openCompressedStream(transport, { readable: false });
  const first = Buffer.alloc(700_000, 42);
  const second = Buffer.alloc(600_000, 13);
  assert.equal(writer.write(first), first.length);
  assert.equal(writer.write(second), 348_576);
  const firstId = writer.lastWrittenBlock();
  assert.equal(firstId.streamId.length, 16);
  assert.equal(firstId.blockIndex, 0);
  const checkpoint = writer.nextWriteBlock();
  assert.equal(checkpoint.blockIndex, 1);
  writer.close();
  writer.close();
  assert.throws(() => writer.write(second), /closed/);

  const resumedTransport = memoryTransport();
  const resumedWriter = zar.openCompressedStream(resumedTransport, {
    readable: false, nextWrite: checkpoint,
  });
  const tail = second.subarray(348_576);
  assert.equal(resumedWriter.write(tail), tail.length);
  resumedWriter.flush();
  assert.deepEqual(resumedWriter.lastWrittenBlock(), checkpoint);
  resumedWriter.close();

  const reader = zar.openCompressedStream(memoryTransport(transport.bytes()), { writable: false });
  assert.equal(reader.lastReadBlock(), undefined);
  const part = reader.read(1024);
  assert.equal(reader.lastReadBlock(), undefined);
  const rest = reader.read(1_048_576);
  assert.deepEqual(Buffer.concat([part, rest]), Buffer.concat([first, second.subarray(0, 348_576)]));
  assert.deepEqual(reader.lastReadBlock(), firstId);
  assert.equal(reader.read(10).length, 0);
  reader.close();

  const resumedReader = zar.openCompressedStream(memoryTransport(resumedTransport.bytes()), {
    writable: false, nextRead: checkpoint,
  });
  assert.deepEqual(Buffer.from(resumedReader.read(1_048_576)), tail);
  assert.deepEqual(resumedReader.lastReadBlock(), checkpoint);
  resumedReader.close();
});

test("compressed stream validates callbacks, failures, legacy mode and resource lifetime", async () => {
  const zar = await createWasizarlib();
  const transport = memoryTransport();
  assert.throws(() => zar.openCompressedStream({}), /readable or writable/);
  assert.throws(() => zar.openCompressedStream({ write() {} }), /write and flush/);
  assert.throws(() => zar.openCompressedStream(transport, {
    nextRead: { streamId: new Uint8Array(15), blockIndex: 0 },
  }), /16 streamId/);
  assert.throws(() => zar.openCompressedStream(transport, {
    nextWrite: { streamId: new Uint8Array(16), blockIndex: -1 },
  }), /u32/);
  assert.throws(() => zar.openCompressedStream(transport, {
    legacy: true, nextRead: { streamId: new Uint8Array(16), blockIndex: 0 },
  }), /legacy/);

  const legacy = zar.openCompressedStream(transport, { readable: false, legacy: true });
  assert.throws(() => legacy.read(1), /not readable/);
  assert.throws(() => legacy.write(Buffer.alloc(1_048_577)), /1 MiB/);
  assert.throws(() => legacy.read(-1), /u32/);
  legacy.write(Buffer.from("legacy"));
  legacy.flush();
  assert.equal(legacy.lastWrittenBlock(), undefined);
  legacy.close();
  const legacyReader = zar.openCompressedStream(memoryTransport(transport.bytes()), {
    writable: false, legacy: true,
  });
  assert.equal(Buffer.from(legacyReader.read(100)).toString(), "legacy");
  assert.equal(legacyReader.lastReadBlock(), undefined);
  assert.throws(() => legacyReader.write(Buffer.from("x")), /not writable/);
  legacyReader.close();

  const invalidRead = zar.openCompressedStream({ read: (max) => Buffer.alloc(max + 1) });
  assert.throws(() => invalidRead.read(1), /invalid synchronous read/);
  invalidRead.close();
  const invalidWrite = zar.openCompressedStream({ write: () => 0, flush() {} });
  invalidWrite.write(Buffer.from("x"));
  assert.throws(() => invalidWrite.flush(), /failed to write whole buffer/);
  invalidWrite.close();
  const corrupt = Buffer.from(transport.bytes());
  corrupt[corrupt.length - 1] ^= 0xff;
  const corruptReader = zar.openCompressedStream(memoryTransport(corrupt), { writable: false, legacy: true });
  assert.throws(() => corruptReader.read(100));
  assert.throws(() => corruptReader.read(100), /resume on a new stream/);
  corruptReader.close();

  const broken = zar.openCompressedStream({
    write: (bytes) => bytes.length,
    flush() { throw new Error("flush failed"); },
  });
  broken.write(Buffer.from("x"));
  assert.throws(() => broken.flush(), /flush failed/);
  assert.ok(broken.lastWrittenBlock());
  assert.throws(() => broken.write(Buffer.from("y")), /resume on a new stream/);
  assert.throws(() => broken.flush(), /resume on a new stream/);
  broken.close();

  let reentrant;
  const bad = zar.openCompressedStream({
    write() { reentrant.close(); return 1; },
    flush() {},
  });
  reentrant = bad;
  bad.write(Buffer.from("x"));
  assert.throws(() => bad.flush(), /cannot be reentered/);
  assert.throws(() => bad.flush(), /resume on a new stream|failed/);
  bad.close();

  const asyncFlush = zar.openCompressedStream({ write: (bytes) => bytes.length, flush: () => Promise.resolve() });
  assert.throws(() => asyncFlush.flush(), /invalid synchronous flush/);
  assert.throws(() => asyncFlush.write(Buffer.from("x")), /resume on a new stream/);
  asyncFlush.close();
});
