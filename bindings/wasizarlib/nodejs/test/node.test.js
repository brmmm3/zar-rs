import assert from "node:assert/strict";
import { mkdir, mkdtemp, readFile, rm, unlink, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { createWasizarlib } from "../index.js";

function tarFile(name, contents) {
  const data = Buffer.from(contents);
  const header = Buffer.alloc(512);
  header.write(name, 0, "utf8");
  header.write("0000644\0", 100, "ascii");
  header.write("0000000\0", 108, "ascii");
  header.write("0000000\0", 116, "ascii");
  header.write(`${data.length.toString(8).padStart(11, "0")}\0`, 124, "ascii");
  header.write("00000000000\0", 136, "ascii");
  header.fill(0x20, 148, 156);
  header.write("0", 156, "ascii");
  header.write("ustar\0", 257, "ascii");
  header.write("00", 263, "ascii");
  const checksum = header.reduce((sum, byte) => sum + byte, 0);
  header.write(`${checksum.toString(8).padStart(6, "0")}\0 `, 148, "ascii");
  return Buffer.concat([header, data, Buffer.alloc((512 - data.length % 512) % 512)]);
}

test("request-object helpers preserve binary passwords", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-password-"));
  try {
    await writeFile(path.join(directory, "input"), "data");
    const zar = await createWasizarlib({ preopens: { "/data": directory } });
    const password = Buffer.from([255, 0, 128]);
    const next = new Uint8Array([254, 0, 129]);
    zar.execute("create_archive", JSON.stringify({
      archive: "/data/archive.zar", paths: ["/data/input"], password: Array.from(password),
    }));
    zar.changeEncryptionForCommits({
      archive: "/data/archive.zar", from_id: "00000001", to_id: "00000001",
      passwords: { "00000001": password }, new_password: next,
    });
    const listing = JSON.parse(zar.execute("list_archive", JSON.stringify({
      archive: "/data/archive.zar", password: Array.from(next),
    })));
    assert.ok(listing.some((entry) => entry.path.endsWith("input")));
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("WASI progress, cancellation, and overwrite callbacks", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-controls-"));
  try {
    await writeFile(path.join(directory, "input"), "new");
    const zar = await createWasizarlib({ preopens: { "/data": directory } });
    zar.execute("create_archive", JSON.stringify({ archive: "/data/archive.zar", paths: ["/data/input"] }));
    await mkdir(path.join(directory, "output/data"), { recursive: true });
    await writeFile(path.join(directory, "output/data/input"), "old");
    const request = JSON.stringify({ archive: "/data/archive.zar", destination: "/data/output", existing: "ask" });
    const events = [], prompts = [];
    zar.executeWithCallbacks("extract_archive", request, {
      onProgress: (kind, message, value) => events.push([kind, message, value]),
      confirmOverwrite: (prompt) => { prompts.push(prompt); return "no"; },
    });
    assert.ok(events.length && prompts.length);
    assert.equal(await readFile(path.join(directory, "output/data/input"), "utf8"), "old");
    zar.executeWithCallbacks("extract_archive", request, { confirmOverwrite: () => "yes" });
    assert.equal(await readFile(path.join(directory, "output/data/input"), "utf8"), "new");
    const check = JSON.stringify({ archive: "/data/archive.zar" });
    assert.throws(() => zar.executeWithCallbacks("check_archive", check, { isCancelled: () => true }), /cancel/i);
    const marker = new Error("callback failure");
    assert.throws(() => zar.executeWithCallbacks("check_archive", check, { onProgress: () => { throw marker; } }),
      (error) => error === marker);
    assert.throws(() => zar.executeWithCallbacks("check_archive", check, { isCancelled: () => 1 }), /invalid synchronous/);
    assert.throws(() => zar.executeWithCallbacks("list_archive", check, {}), /not supported/);
    const byteRequest = JSON.stringify({
      archive_bytes: [...await readFile(path.join(directory, "archive.zar"))],
      limits: {
        max_archive_bytes: 1000000, max_commits: 20, max_total_header_size: 1000000,
        max_frame_payload_size: 1000000, max_uncompressed_block_size: 1000000,
        max_blocks: 100, max_logical_header_size: 1000000, max_memory_kib: 0,
        max_iterations: 0, max_parallelism: 0, max_total_kib_iterations: 0,
      },
    });
    let read = 0n;
    zar.executeWithCallbacks("list_archive_bytes", byteRequest, {
      onProgress: (kind, _, value) => { if (kind === "advance") read += value; },
    });
    assert.ok(read > 0n);
    read = 0n;
    assert.throws(() => zar.executeWithCallbacks("list_archive_bytes", byteRequest, {
      onProgress: (kind, _, value) => { if (kind === "advance") read += value; },
      isCancelled: () => read > 0n,
    }), /cancel/i);
    assert.ok(read > 0n);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("WASI extracts external tar archives", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-tar-"));
  try {
    await writeFile(
      path.join(directory, "input.tar"),
      Buffer.concat([tarFile("first.txt", "first"), tarFile("second.txt", "second"), Buffer.alloc(1024)]),
    );
    const { execute } = await createWasizarlib({ preopens: { "/data": directory } });
    execute("extract_archive", JSON.stringify({ archive: "/data/input.tar", destination: "/data/output" }));
    assert.equal(await readFile(path.join(directory, "output/first.txt"), "utf8"), "first");
    assert.equal(await readFile(path.join(directory, "output/second.txt"), "utf8"), "second");
    await writeFile(path.join(directory, "output/first.txt"), "preserved");
    await unlink(path.join(directory, "output/second.txt"));
    execute("extract_archive", JSON.stringify({
      archive: "/data/input.tar",
      destination: "/data/output",
      existing: "skip",
    }));
    assert.equal(await readFile(path.join(directory, "output/first.txt"), "utf8"), "preserved");
    assert.equal(await readFile(path.join(directory, "output/second.txt"), "utf8"), "second");
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("Node.js executes archive operations through the WASI component", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-node-"));

  try {
    await writeFile(path.join(directory, "input.txt"), "Node.js WASI support");
    const { execute } = await createWasizarlib({
      preopens: { "/data": directory },
    });
    const response = execute(
      "create_archive",
      JSON.stringify({
        archive: "/data/example.zar",
        paths: ["/data/input.txt"],
      }),
    );

    assert.ok(JSON.parse(response).block_size > 0);
    const listing = JSON.parse(execute("list_archive", JSON.stringify({ archive: "/data/example.zar", details: true })));
    assert.ok(listing.some((entry) => typeof entry.details.compression_ratio === "number"));
    const info = JSON.parse(execute("info_archive", JSON.stringify({ archive: "/data/example.zar", include_blocks: true })));
    assert.ok(info[0].blocks.length > 0);
    assert.equal(info[0].header_changes.files_added_or_updated, 1);
    assert.ok((await readFile(path.join(directory, "example.zar"))).length > 0);
    const matches = JSON.parse(execute("grep_archive", JSON.stringify({
      archive: "/data/example.zar", file_filter: "*.txt", pattern: "WASI",
    })));
    assert.equal(matches.length, 1);
    assert.ok(matches[0].path.endsWith("input.txt"));
    assert.equal(matches[0].lines[0].is_match, true);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("Node.js overlay workflow uses base state", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-overlay-"));
  try {
    await writeFile(path.join(directory, "first"), "first");
    await writeFile(path.join(directory, "second"), "second");
    const zar = await createWasizarlib({ preopens: { "/data": directory } });
    const base = "/data/base.zar", overlay = "/data/overlay.zar";
    zar.execute("create_archive", JSON.stringify({ archive: base, paths: ["/data/first"] }));
    zar.createOverlayArchive({ base, overlay });
    zar.addOverlay({ base, overlay, paths: ["/data/second"] });
    zar.removeOverlayEntries({ base, overlay, paths: ["data/first"] });
    zar.updateOverlayCustomMetadata({ base, overlay, set: { project: "test" } });
    assert.deepEqual(zar.readCustomMetadataWithOverlay({ base, overlay }), { project: "test" });
    const entries = zar.listArchiveWithOverlay({ base, overlay });
    assert.ok(entries.some((entry) => entry.path === "data/second"));
    assert.ok(!entries.some((entry) => entry.path === "data/first"));
    zar.combineArchives({ base, overlay, destination: "/data/combined.zar" });
    assert.deepEqual(JSON.parse(zar.execute("list_archive", JSON.stringify({ archive: "/data/combined.zar" }))), entries);
    zar.saveOverlayArchive({ base, overlay, destination: "/data/saved.zar" });
    const saved = JSON.parse(zar.execute("list_archive", JSON.stringify({ archive: "/data/saved.zar" })));
    assert.deepEqual(saved.map(({ path, size }) => ({ path, size })), entries.map(({ path, size }) => ({ path, size })));
    const contents = JSON.parse(zar.execute("extract_archive_to_memory", JSON.stringify({ archive: "/data/saved.zar" })));
    assert.equal(Buffer.from(contents["data/second"]).toString(), "second");
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("Node.js returns directional diff maps", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-diff-"));
  try {
    const input = path.join(directory, "input.txt");
    const archive = "/data/history.zar";
    await writeFile(input, "old");
    const { execute, diffArchive } = await createWasizarlib({ preopens: { "/data": directory } });
    const request = { archive, paths: ["/data/input.txt"] };
    execute("create_archive", JSON.stringify(request));
    await writeFile(input, "newer");
    execute("add_archive", JSON.stringify(request));
    const result = diffArchive({ archive, start: "00000001", end: "00000002" });
    assert.deepEqual(result, {
      added: {}, removed: {}, changed: { "data/input.txt": { old_size: 3, new_size: 5 } },
    });
    assert.throws(() => diffArchive({ archive, start: "invalid", end: "00000002" }));
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("Node.js removes selected commits to a separate archive", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-remove-"));
  try {
    await writeFile(path.join(directory, "first.txt"), "first");
    await writeFile(path.join(directory, "second.txt"), "second");
    const { execute, removeArchiveCommits } = await createWasizarlib({ preopens: { "/data": directory } });
    const archive = "/data/source.zar";
    execute("create_archive", JSON.stringify({ archive, paths: ["/data/first.txt"] }));
    execute("add_archive", JSON.stringify({ archive, paths: ["/data/second.txt"] }));
    assert.equal(removeArchiveCommits(archive, ["00000002"], { output: "/data/result.zar" }), true);
    assert.equal(JSON.parse(execute("check_archive", JSON.stringify({ archive }))).commits, 2);
    assert.equal(JSON.parse(execute("check_archive", JSON.stringify({ archive: "/data/result.zar" }))).commits, 1);
    assert.throws(() => removeArchiveCommits(archive, ["bad"]));
    execute("encrypt_archive_commits", JSON.stringify({
      archive, from_id: "00000002", to_id: "00000002",
      new_password: "secret", encryption_scope: "header-and-data",
    }));
    assert.throws(() => removeArchiveCommits(archive, ["00000001"], { output: "/data/encrypted.zar" }));
    assert.equal(removeArchiveCommits(archive, ["00000001"], {
      output: "/data/encrypted.zar", passwords: { "00000002": new TextEncoder().encode("secret") },
    }), true);
    assert.throws(() => removeArchiveCommits(archive, ["00000001"], {
      password: "secret", passwords: { default: "secret" },
    }), /only once/);
    assert.throws(() => removeArchiveCommits(archive, ["00000001"], {
      passwords: { default: null },
    }), /password must be/);
    assert.throws(() => removeArchiveCommits(archive, ["00000001"], { passwords: [] }),
      /passwords must be/);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("Node.js renames entries with binary passwords", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-rename-"));
  try {
    await writeFile(path.join(directory, "first"), "first");
    await writeFile(path.join(directory, "second"), "second");
    const { execute, renameArchiveEntries } = await createWasizarlib({ preopens: { "/data": directory } });
    const archive = "/data/source.zar";
    execute("create_archive", JSON.stringify({ archive, paths: ["/data/first", "/data/second"] }));
    const archiveFile = path.join(directory, "source.zar");
    const before = await readFile(archiveFile);
    for (const renames of [[], new Array(1), [{ from: "../bad", to: "new" }],
      [{ from: "data/first", to: 1 }], [{ from: "data/first", to: "data/second" }]]) {
      assert.throws(() => renameArchiveEntries(archive, renames));
      assert.deepEqual(await readFile(archiveFile), before);
    }
    assert.throws(() => renameArchiveEntries(archive, [{ from: "data/first", to: "moved" }],
      { base: "/data/missing.zar" }));
    assert.deepEqual(await readFile(archiveFile), before);
    renameArchiveEntries(archive, [
      { from: "data/first", to: "moved" }, { from: "data/second", to: "other" },
    ]);
    assert.deepEqual(JSON.parse(execute("extract_archive_to_memory", JSON.stringify({ archive }))),
      { moved: [102, 105, 114, 115, 116], other: [115, 101, 99, 111, 110, 100] });
    const binary = new Uint8Array([0, 255, 42]);
    renameArchiveEntries(archive, [{ from: "moved", to: "encrypted" }],
      { password: binary, aead: "chacha20-poly1305" });
    const encrypted = await readFile(archiveFile);
    assert.throws(() => renameArchiveEntries(archive, [{ from: "encrypted", to: "bad" }],
      { password: "wrong" }));
    assert.deepEqual(await readFile(archiveFile), encrypted);
    renameArchiveEntries(archive, [{ from: "encrypted", to: "empty" }],
      { password: new Uint8Array(), passwords: { "00000003": binary } });
    renameArchiveEntries(archive, [{ from: "empty", to: "final" }],
      { passwords: { "00000003": binary, "00000004": new Uint8Array() } });
    const info = JSON.parse(execute("info_archive", JSON.stringify({ archive })));
    assert.deepEqual(info.map((commit) => commit.header_encrypted), [false, false, true, true, false]);
    assert.deepEqual(binary, new Uint8Array([0, 255, 42]));
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("Node.js updates commit details", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-details-"));
  try {
    await writeFile(path.join(directory, "input.txt"), "content");
    const { execute, updateCommitDetails } = await createWasizarlib({ preopens: { "/data": directory } });
    const archive = "/data/history.zar";
    execute("create_archive", JSON.stringify({ archive, paths: ["/data/input.txt"], commit_name: "first" }));
    updateCommitDetails({ archive, commit: "00000001", name: "new", description: "description" });
    const info = JSON.parse(execute("info_archive", JSON.stringify({ archive })));
    assert.equal(info[0].name, "new");
    assert.equal(info[0].description, "description");
    updateCommitDetails({ archive, commit: "00000001", name: null });
    assert.equal(JSON.parse(execute("info_archive", JSON.stringify({ archive })))[0].name, null);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("WASI exposes commit encryption and decryption operations", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-transform-"));

  try {
    const first = path.join(directory, "first.txt");
    const second = path.join(directory, "second.txt");
    const archive = "/data/source.zar";
    const output = "/data/transformed.zar";
    await writeFile(first, "first");
    await writeFile(second, "second");
    const { execute, changeEncryptionForCommits } = await createWasizarlib({
      preopens: { "/data": directory },
    });

    execute("create_archive", JSON.stringify({ archive, paths: ["/data/first.txt"] }));
    execute("add_archive", JSON.stringify({ archive, paths: ["/data/second.txt"] }));
    execute(
      "encrypt_archive_commits",
      JSON.stringify({
        archive,
        from_id: "00000002",
        to_id: "00000002",
        output,
        new_password: "current password",
        encryption_scope: "header-and-data",
        strict: true,
      }),
    );
    const encryptedInfo = JSON.parse(execute("info_archive", JSON.stringify({ archive: output })));
    assert.equal(encryptedInfo[1].header_encrypted, true);
    assert.equal(encryptedInfo[1].data_encrypted, true);

    changeEncryptionForCommits({
      archive: output, from_id: "00000001", to_id: "00000002",
      password: "current password", new_password: "new password", strict: true,
    });
    const changedInfo = JSON.parse(execute("info_archive", JSON.stringify({ archive: output })));
    assert.equal(changedInfo[0].header_encrypted, false);
    assert.equal(changedInfo[1].header_encrypted, true);

    execute(
      "decrypt_archive_commits",
      JSON.stringify({
        archive: output,
        from_id: "00000002",
        to_id: "00000002",
        password: "new password",
        strict: true,
      }),
    );
    const decryptedInfo = JSON.parse(execute("info_archive", JSON.stringify({ archive: output })));
    assert.equal(decryptedInfo[1].header_encrypted, false);
    assert.equal(decryptedInfo[1].data_encrypted, false);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("WASI removes and joins encrypted entries", async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "wasizarlib-encrypted-mutation-"));
  try {
    await writeFile(path.join(directory, "first"), "first");
    await writeFile(path.join(directory, "second"), "second");
    const { execute } = await createWasizarlib({ preopens: { "/data": directory } });
    const archive = "/data/source.zar";
    execute("create_archive", JSON.stringify({ archive, paths: ["/data/first"], password: "old" }));
    execute("add_archive", JSON.stringify({ archive, paths: ["/data/second"], password: "old" }));
    execute("remove_archive", JSON.stringify({
      archive, paths: ["data/first"], password: "new",
      passwords: { "00000001": "old", "00000002": "old" },
    }));
    execute("join_archive", JSON.stringify({
      archive, from_id: "00000001", to_id: "00000003",
      passwords: { "00000001": "old", "00000002": "old", "00000003": "new" },
      new_password: "joined",
    }));
    const files = JSON.parse(execute("extract_archive_to_memory", JSON.stringify({ archive, password: "joined" })));
    assert.equal(Buffer.from(files["data/second"]).toString(), "second");
    assert.equal(files["data/first"], undefined);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});
