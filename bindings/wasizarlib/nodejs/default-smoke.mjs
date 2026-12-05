import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { filesystem } from "@bytecodealliance/preview2-shim";
import { WASIShim } from "@bytecodealliance/preview2-shim/instantiation";

const streamingOnly = process.argv[2] === "--streaming-only";
const directory = new URL(streamingOnly ? "./dist/streaming/" : "./dist/default/", import.meta.url);
const { instantiate } = await import(new URL(
  streamingOnly ? "wasizarlib-streaming.js" : "wasizarlib-default.js", directory,
));
const runtime = new WASIShim({
  filesystem: filesystem.createFilesystem({ preopens: {} }),
  sandbox: { env: {}, args: [], enableNetwork: false },
});
const handles = [
  { bytes: Buffer.alloc(0), position: 0 },
  { bytes: Buffer.from("payload"), position: 0 },
  { bytes: Buffer.alloc(0), position: 0 },
];
let pending = Buffer.alloc(0);
let response = Buffer.alloc(0);
let connections = 0;
let closes = 0;
const imports = runtime.getImportObject();
imports["zar:wasizarlib/streams"] = {
  read(handle, max) {
    const stream = handles[handle];
    const result = stream.bytes.subarray(stream.position, stream.position + max);
    stream.position += result.length;
    return result;
  },
  write(handle, bytes) {
    const stream = handles[handle];
    const end = stream.position + bytes.length;
    if (end > stream.bytes.length) {
      const expanded = Buffer.alloc(end);
      stream.bytes.copy(expanded);
      stream.bytes = expanded;
    }
    Buffer.from(bytes).copy(stream.bytes, stream.position);
    stream.position = end;
    return bytes.length;
  },
  seek(handle, position) {
    const stream = handles[handle];
    const base = position.tag === "start" ? 0
      : position.tag === "current" ? stream.position : stream.bytes.length;
    stream.position = base + Number(position.val);
    assert.ok(Number.isSafeInteger(stream.position) && stream.position >= 0);
    return BigInt(stream.position);
  },
};
if (!streamingOnly) imports["zar:wasizarlib/recovery-streams"] = {
  connect() { connections++; return 7; },
  write(handle, bytes) {
    assert.equal(handle, 7);
    pending = Buffer.concat([pending, Buffer.from(bytes)]);
    return bytes.length;
  },
  flush(handle) {
    assert.equal(handle, 7);
    if (!pending.equals(Buffer.from("ZARREC01"))) {
      assert.equal(pending.readUInt32LE(0), 0);
      response = Buffer.concat([Buffer.from([2]), pending.subarray(4)]);
    }
    pending = Buffer.alloc(0);
  },
  read(handle, max) {
    assert.equal(handle, 7);
    const result = response.subarray(0, max);
    response = response.subarray(result.length);
    return result;
  },
  close(handle) { assert.equal(handle, 7); closes++; },
};

const component = await instantiate(async (path) => {
  const bytes = await readFile(new URL(path, directory));
  return WebAssembly.compile(bytes);
}, imports);
const operations = component["zar:wasizarlib/operations@0.5.0"];
const recoverable = component["zar:wasizarlib/recoverable@0.5.0"];
assert.throws(() => operations.execute("check_archive", "not-json"), /invalid request JSON/);
operations.createFromStreamsBytes(0, [{ path: "file", handle: 1 }],
  { blockSize: 65536, compressionLevel: 1 }, "{}");
assert.equal(operations.extractToStreamBytes(0, "file", 2, undefined, [], undefined), 7n);
assert.equal(handles[2].bytes.toString(), "payload");
const limits = {
  max_archive_bytes: 1000000, max_commits: 20, max_total_header_size: 1000000,
  max_frame_payload_size: 1000000, max_uncompressed_block_size: 1000000,
  max_blocks: 100, max_logical_header_size: 1000000, max_memory_kib: 0,
  max_iterations: 0, max_parallelism: 0, max_total_kib_iterations: 0,
};
assert.deepEqual(JSON.parse(operations.execute("list_commit_ids_bytes",
  JSON.stringify({ archive_bytes: Array.from(handles[0].bytes), limits }))), ["00000001"]);
if (streamingOnly) {
  assert.equal(recoverable, undefined);
  console.log("Streaming-only component instantiated without recovery imports");
} else {
  recoverable.send(1, 0, { maxReconnects: 0, reconnectDelayMs: 0n });
  assert.equal(connections, 1);
  assert.equal(closes, 1);
  console.log("Default component instantiated and exercised JSON, streaming, and recovery");
}
