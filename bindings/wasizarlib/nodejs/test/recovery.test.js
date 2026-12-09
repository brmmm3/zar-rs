import assert from "node:assert/strict";
import test from "node:test";
import { zstdDecompressSync } from "node:zlib";
import { createWasizarlib, RecoveryError } from "../index.js";

const options = { maxReconnects: 2, reconnectDelayMs: 1 };
const magic = Buffer.from("ZARREC01");
const u32 = (value) => { const result = Buffer.alloc(4); result.writeUInt32LE(value); return result; };
const u64 = (value) => { const result = Buffer.alloc(8); result.writeBigUInt64LE(BigInt(value)); return result; };

function source(data) {
  let position = 0;
  return {
    read(max) {
      const bytes = data.subarray(position, position + Math.min(max, 7));
      position += bytes.length;
      return bytes;
    },
  };
}

function encodedBlock(zar, data, id) {
  const chunks = [];
  const writer = zar.openCompressedStream({
    write(bytes) { chunks.push(Buffer.from(bytes)); return bytes.length; },
    flush() {},
  }, { readable: false, nextWrite: id });
  assert.equal(writer.write(data), data.length);
  writer.flush();
  writer.close();
  return Buffer.concat(chunks);
}

test("sender retransmits identical block after lost acknowledgement", async () => {
  const zar = await createWasizarlib();
  let connections = 0, closes = 0;
  const blocks = [];
  zar.sendRecoverableStream(source(Buffer.from("sender\0payload")), () => {
    const number = ++connections;
    let pending = Buffer.alloc(0), response = Buffer.alloc(0);
    return {
      write(bytes) {
        const n = Math.min(bytes.length, 9);
        pending = Buffer.concat([pending, Buffer.from(bytes.subarray(0, n))]);
        return n;
      },
      flush() {
        if (pending.equals(magic)) {
          pending = Buffer.alloc(0);
          return;
        }
        const length = pending.readUInt32LE(0);
        if (length === 0) {
          response = Buffer.concat([Buffer.from([2]), pending.subarray(4)]);
        } else {
          const block = pending.subarray(4);
          assert.equal(block.length, length);
          blocks.push(Buffer.from(block));
          const data = zstdDecompressSync(block.subarray(20));
          response = Buffer.concat([Buffer.from([1]), data.subarray(0, 16), block.subarray(8, 12)]);
        }
        pending = Buffer.alloc(0);
      },
      read(max) {
        if (number === 1) throw Object.assign(new Error("ack lost"), { code: "ECONNRESET" });
        const result = response.subarray(0, Math.min(max, 3));
        response = response.subarray(result.length);
        return result;
      },
      close() { closes++; },
    };
  }, options);
  assert.equal(connections, 2);
  assert.equal(closes, 2);
  assert.equal(blocks.length, 2);
  assert.deepEqual(blocks[0], blocks[1]);
});

test("receiver suppresses duplicates after acknowledgement failure", async () => {
  const zar = await createWasizarlib();
  const id = { streamId: Buffer.alloc(16, 0x42), blockIndex: 0 };
  const payload = Buffer.from("receiver\0payload");
  const encoded = encodedBlock(zar, payload, id);
  const frame = Buffer.concat([u32(encoded.length), encoded]);
  const end = Buffer.concat([u32(0), id.streamId, u64(1)]);
  const inputs = [Buffer.concat([magic, frame]), Buffer.concat([magic, frame, end])];
  const received = [], acknowledgements = [];
  let attempts = 0, closes = 0;
  zar.receiveRecoverableStream({
    write(bytes) {
      const part = bytes.subarray(0, 4);
      received.push(Buffer.from(part));
      return part.length;
    },
  }, () => {
    const number = attempts++;
    let data = inputs[number];
    return {
      read(max) {
        const part = data.subarray(0, Math.min(max, 5));
        data = data.subarray(part.length);
        return part;
      },
      write(bytes) {
        if (number === 0) throw new RecoveryError("broken-pipe", "ack lost");
        const part = bytes.subarray(0, 6);
        acknowledgements.push(Buffer.from(part));
        return part.length;
      },
      flush() {},
      close() { closes++; },
    };
  }, options);
  assert.equal(attempts, 2);
  assert.equal(closes, 2);
  assert.deepEqual(Buffer.concat(received), payload);
  assert.deepEqual(Buffer.concat(acknowledgements), Buffer.concat([
    Buffer.from([1]), id.streamId, u32(0), Buffer.from([2]), id.streamId, u64(1),
  ]));
});

test("callback errors, retry exhaustion, cleanup, and validation are surfaced", async () => {
  const zar = await createWasizarlib();
  const retry = new RecoveryError("timed-out", "timeout");
  let calls = 0;
  assert.throws(() => zar.sendRecoverableStream(source(Buffer.alloc(0)), () => {
    calls++;
    throw retry;
  }, options), (error) => error === retry);
  assert.equal(calls, 3);

  const fatal = new Error("fatal");
  calls = 0;
  assert.throws(() => zar.sendRecoverableStream(source(Buffer.alloc(0)), () => {
    calls++;
    throw fatal;
  }, options), (error) => error === fatal);
  assert.equal(calls, 1);
  assert.throws(() => zar.sendRecoverableStream(source(Buffer.alloc(0)), () => {
    throw Object.assign(new Error("bad kind"), { kind: "not-a-kind" });
  }, options), /unknown recovery error kind/);

  const closeErrors = [];
  calls = 0;
  assert.throws(() => zar.sendRecoverableStream(source(Buffer.alloc(0)), () => {
    calls++;
    return {
      read() { return Buffer.alloc(0); },
      write() { throw retry; },
      flush() {},
      close() { const error = new Error(`close ${calls}`); closeErrors.push(error); throw error; },
    };
  }, { maxReconnects: 1, reconnectDelayMs: 0 }), (error) => {
    assert.ok(error instanceof AggregateError);
    assert.deepEqual(error.errors, [retry, ...closeErrors]);
    return true;
  });
  assert.equal(calls, 2);

  let closed = 0;
  assert.throws(() => zar.sendRecoverableStream(source(Buffer.alloc(0)), () => ({
    close() { closed++; },
  }), options), /connector must return/);
  assert.equal(closed, 1);
  assert.throws(() => zar.sendRecoverableStream(source(Buffer.alloc(0)), () => {}, {
    maxReconnects: -1,
  }), /u32/);
  assert.throws(() => zar.receiveRecoverableStream({}, () => {}), /endpoint must provide write/);
});

test("successful transfer still reports cleanup failure", async () => {
  const zar = await createWasizarlib();
  let input = Buffer.concat([magic, u32(0), Buffer.alloc(16), u64(0)]);
  const closeError = new Error("cleanup failed");
  assert.throws(() => zar.receiveRecoverableStream({ write(bytes) { return bytes.length; } }, () => ({
    read(max) {
      const part = input.subarray(0, max);
      input = input.subarray(part.length);
      return part;
    },
    write(bytes) { return bytes.length; },
    flush() {},
    close() { throw closeError; },
  }), options), (error) => {
    assert.ok(error instanceof AggregateError);
    assert.deepEqual(error.errors, [closeError]);
    return true;
  });
});

test("native protocol errors, endpoint failures and reentrancy are not retried", async () => {
  const zar = await createWasizarlib();
  const sourceError = new Error("source failed");
  let calls = 0;
  assert.throws(() => zar.sendRecoverableStream({ read() { throw sourceError; } }, () => {
    calls++;
  }, options), (error) => error === sourceError);
  assert.equal(calls, 0);

  assert.throws(() => zar.receiveRecoverableStream({ write(bytes) { return bytes.length; } }, () => {
    if (++calls === 1) throw new RecoveryError("timed-out", "transient");
    let data = Buffer.alloc(8);
    return {
      read(max) { const result = data.subarray(0, max); data = data.subarray(result.length); return result; },
      write(bytes) { return bytes.length; },
      flush() {},
      close() {},
    };
  }, options), /invalid recovery protocol/);
  assert.equal(calls, 2);

  const id = { streamId: Buffer.alloc(16, 0x31), blockIndex: 0 };
  const block = encodedBlock(zar, Buffer.from("data"), id);
  let wire = Buffer.concat([magic, u32(block.length), block]);
  const destinationError = new Error("destination failed");
  const cleanupError = new Error("close failed");
  calls = 0;
  assert.throws(() => zar.receiveRecoverableStream({ write() { throw destinationError; } }, () => {
    calls++;
    return {
      read(max) { const result = wire.subarray(0, max); wire = wire.subarray(result.length); return result; },
      write(bytes) { return bytes.length; },
      flush() {},
      close() { throw cleanupError; },
    };
  }, options), (error) => {
    assert.ok(error instanceof AggregateError);
    assert.deepEqual(error.errors, [destinationError, cleanupError]);
    return true;
  });
  assert.equal(calls, 1);

  assert.throws(() => zar.sendRecoverableStream(source(Buffer.alloc(0)), () => {
    zar.execute("check_archive", "{}");
  }, options), /cannot be reentered/);
  assert.throws(() => zar.sendRecoverableStream(source(Buffer.alloc(0)), () => {
    throw Object.assign(new Error("not retryable"), { code: "toString" });
  }, options), /not retryable/);
});

test("every explicit retry kind honors the reconnect limit", async () => {
  const zar = await createWasizarlib();
  for (const kind of [
    "unexpected-eof", "broken-pipe", "connection-aborted", "connection-reset",
    "connection-refused", "not-connected", "timed-out", "would-block",
  ]) {
    let calls = 0;
    const error = new RecoveryError(kind, kind);
    assert.throws(() => zar.sendRecoverableStream(source(Buffer.alloc(0)), () => {
      calls++;
      throw error;
    }, { maxReconnects: 1, reconnectDelayMs: 0 }), (actual) => actual === error);
    assert.equal(calls, 2, kind);
  }
});
