import { readFile } from "node:fs/promises";
import { filesystem } from "@bytecodealliance/preview2-shim";
import { WASIShim } from "@bytecodealliance/preview2-shim/instantiation";

const generatedDirectory = new URL("./dist/component/", import.meta.url);
const componentModule = await import(
  new URL("./dist/component/wasizarlib.js", import.meta.url)
);

async function loadCoreModule(path) {
  const bytes = await readFile(new URL(path, generatedDirectory));
  return WebAssembly.compile(bytes);
}

const recoveryKinds = new Set([
  "unexpected-eof", "broken-pipe", "connection-aborted", "connection-reset",
  "connection-refused", "not-connected", "timed-out", "would-block",
]);
const recoveryCodes = {
  EPIPE: "broken-pipe", ECONNABORTED: "connection-aborted",
  ECONNRESET: "connection-reset", ECONNREFUSED: "connection-refused",
  ENOTCONN: "not-connected", ETIMEDOUT: "timed-out",
  EAGAIN: "would-block", EWOULDBLOCK: "would-block",
};

function passwordOptions(password, passwords) {
  const bytes = (value) => {
    if (typeof value === "string") return new TextEncoder().encode(value);
    if (value instanceof Uint8Array) return value;
    throw new TypeError("password must be a string or Uint8Array");
  };
  if (passwords !== undefined && (passwords === null || typeof passwords !== "object"
      || Array.isArray(passwords) || passwords instanceof Uint8Array)) {
    throw new TypeError("passwords must be an object keyed by commit ID");
  }
  if (passwords !== undefined && Object.hasOwn(passwords, "default")) {
    if (password != null) throw new Error("specify the default password only once");
    password = bytes(passwords.default);
  }
  return [
    password == null ? undefined : bytes(password),
    Object.entries(passwords ?? {}).filter(([commit]) => commit !== "default")
      .map(([commit, value]) => ({ commit, password: bytes(value) })),
  ];
}

function stringifyRequest(request) {
  if (request === null || typeof request !== "object" || Array.isArray(request)) {
    return JSON.stringify(request);
  }
  const copy = { ...request };
  for (const key of ["password", "new_password"]) {
    if (copy[key] instanceof Uint8Array) copy[key] = Array.from(copy[key]);
  }
  if (copy.passwords && typeof copy.passwords === "object" && !Array.isArray(copy.passwords)) {
    copy.passwords = Object.fromEntries(Object.entries(copy.passwords).map(([key, value]) =>
      [key, value instanceof Uint8Array ? Array.from(value) : value]));
  }
  return JSON.stringify(copy);
}

/** Marks a synchronous connector or transport error as retryable. */
export class RecoveryError extends Error {
  constructor(kind, message, options) {
    if (!recoveryKinds.has(kind)) throw new TypeError("unknown recovery error kind");
    super(message, options);
    this.kind = kind;
  }
}

/**
 * Instantiate wasizarlib with only the host directories explicitly preopened.
 *
 * @param {{ preopens?: Record<string, string> }} options
 * @returns {Promise<object>} Synchronous archive operations.
 */
export async function createWasizarlib({ preopens = {} } = {}) {
  const runtime = new WASIShim({
    filesystem: filesystem.createFilesystem({
      preopens,
      enableMutateDirectory: true,
    }),
    sandbox: {
      env: {},
      args: [],
      enableNetwork: false,
    },
  });
  let handles;
  let recoveryState;
  let controlState;
  const call = (handle, method, argument, validate) => {
    try {
      const stream = handles?.[handle];
      if (!stream || typeof stream[method] !== "function") {
        throw new Error(`stream ${handle} does not support ${method}`);
      }
      const result = stream[method](argument);
      if (!validate(result)) throw new Error(`invalid synchronous ${method} result`);
      return result;
    } catch (error) {
      return { tag: "err", val: String(error?.message ?? error) };
    }
  };
  const imports = runtime.getImportObject();
  imports["zar:wasizarlib/streams"] = {
    read: (handle, max) => call(handle, "read", max,
      (value) => value instanceof Uint8Array && value.byteLength <= max),
    write: (handle, bytes) => call(handle, "write", bytes,
      (value) => Number.isInteger(value) && value >= 0 && value <= bytes.length),
    seek: (handle, position) => call(handle, "seek", position,
      (value) => typeof value === "bigint" && value >= 0n && value <= 0xffffffffffffffffn),
  };
  const message = (error) => String(error?.message ?? error);
  const failure = (error) => {
    const explicit = error?.kind;
    if (explicit !== undefined && !recoveryKinds.has(explicit)) {
      return { kind: "fatal", message: `unknown recovery error kind: ${String(explicit)}: ${message(error)}` };
    }
    const code = error?.code;
    return {
      kind: explicit ?? (Object.hasOwn(recoveryCodes, code) ? recoveryCodes[code] : "fatal"),
      message: message(error),
    };
  };
  const recordFailure = (error) => {
    const detail = failure(error);
    recoveryState.lastError = error?.kind !== undefined && !recoveryKinds.has(error.kind)
      ? new TypeError(detail.message, { cause: error }) : error;
    return { tag: "err", val: detail };
  };
  const cleanup = (transport) => {
    try {
      if (transport.close() !== undefined) throw new Error("invalid synchronous close result");
    } catch (error) {
      recoveryState.cleanupErrors.push(error);
      return { tag: "err", val: message(error) };
    }
  };
  const release = (handle) => {
    const transport = handles[handle];
    handles[handle] = undefined;
    recoveryState.open.delete(handle);
    return cleanup(transport);
  };
  const recoveryCall = (handle, method, argument, validate) => {
    try {
      if (!recoveryState?.open.has(handle)) throw new Error(`invalid recovery connection ${handle}`);
      const value = handles[handle][method](argument);
      if (!validate(value)) throw new Error(`invalid synchronous ${method} result`);
      return value;
    } catch (error) {
      return recordFailure(error);
    }
  };
  imports["zar:wasizarlib/recovery-streams"] = {
    connect(handle) {
      let transport;
      try {
        transport = handles[handle]();
        if (!transport || ["read", "write", "flush", "close"]
          .some((method) => typeof transport[method] !== "function")) {
          throw new TypeError("connector must return a synchronous read/write/flush/close transport");
        }
        let index = handles.findIndex((value, i) => i >= 2 && value === undefined);
        if (index < 0) index = handles.length;
        if (index > 0xffffffff) throw new RangeError("too many stream handles");
        handles[index] = transport;
        recoveryState.open.add(index);
        recoveryState.lastError = undefined;
        return index;
      } catch (error) {
        if (transport != null) {
          try {
            if (typeof transport.close === "function") cleanup(transport);
          } catch (closeError) {
            recoveryState.cleanupErrors.push(closeError);
          }
        }
        return recordFailure(error);
      }
    },
    read: (handle, max) => recoveryCall(handle, "read", max,
      (value) => value instanceof Uint8Array && value.byteLength <= max),
    write: (handle, bytes) => recoveryCall(handle, "write", bytes,
      (value) => Number.isInteger(value) && value >= 0 && value <= bytes.length),
    flush: (handle) => recoveryCall(handle, "flush", undefined, (value) => value === undefined),
    close: release,
  };
  const controlCall = (handle, name, args, validate) => {
    try {
      const callback = handles?.[handle]?.[name];
      const result = callback ? callback(...args) : undefined;
      if (!validate(result)) throw new TypeError(`invalid synchronous ${name} result`);
      return result;
    } catch (error) {
      if (!controlState.failed) {
        controlState.failed = true;
        controlState.error = error;
      }
      return { tag: "err", val: message(error) };
    }
  };
  const progressKinds = [
    "message", "advance", "total", "start_phase", "reset_phase",
    "input_summary", "extraction_summary", "warning",
  ];
  imports["zar:wasizarlib/archive-controls"] = {
    event(handle, kind, text, value) {
      const result = controlCall(handle, "onProgress",
        [progressKinds[kind], text, value], (value) => !(value && typeof value.then === "function"));
      return controlState.failed ? result : undefined;
    },
    isCancelled: (handle) => {
      if (!handles?.[handle]?.isCancelled) return false;
      return controlCall(handle, "isCancelled", [], (result) => typeof result === "boolean");
    },
    confirmOverwrite: (handle, prompt) => controlCall(handle, "confirmOverwrite", [prompt],
      (result) => ["yes", "no", "always", "never"].includes(result)),
  };
  const component = await componentModule.instantiate(
    loadCoreModule,
    imports,
  );
  const operations = component["zar:wasizarlib/operations@0.5.0"];
  const recoverable = component["zar:wasizarlib/recoverable@0.5.0"];
  const controlled = component["zar:wasizarlib/controlled-operations@0.5.0"];
  const bounded = component["zar:wasizarlib/bounded-operations@0.5.0"];

  if (!operations || typeof operations.execute !== "function") {
    throw new Error("wasizarlib component did not export operations.execute");
  }
  if (!recoverable || typeof recoverable.send !== "function" || typeof recoverable.receive !== "function") {
    throw new Error("wasizarlib component did not export recoverable streams");
  }
  if (!controlled || typeof controlled.execute !== "function") {
    throw new Error("wasizarlib component did not export controlled operations");
  }
  if (!bounded || typeof bounded.inspectReader !== "function") {
    throw new Error("wasizarlib component did not export bounded reader operations");
  }

  const withStreams = (streams, run) => {
    if (handles) throw new Error("stream operations cannot be reentered");
    handles = streams;
    try {
      return run();
    } finally {
      handles = undefined;
    }
  };
  const recover = (endpoint, connector, options, sending) => {
    if (typeof connector !== "function") throw new TypeError("connector must be a function");
    if (options === null || typeof options !== "object" || Array.isArray(options)) {
      throw new TypeError("recovery options must be an object");
    }
    const maxReconnects = options.maxReconnects ?? 3;
    const delay = options.reconnectDelayMs ?? 100;
    if (!Number.isInteger(maxReconnects) || maxReconnects < 0 || maxReconnects > 0xffffffff) {
      throw new RangeError("maxReconnects must be a u32");
    }
    if (!(typeof delay === "bigint" ? delay >= 0n && delay <= 0xffffffffffffffffn
      : Number.isSafeInteger(delay) && delay >= 0)) {
      throw new RangeError("reconnectDelayMs must be a nonnegative u64");
    }
    const method = sending ? "read" : "write";
    if (typeof endpoint?.[method] !== "function") throw new TypeError(`endpoint must provide ${method}`);
    const state = { open: new Set(), cleanupErrors: [], lastError: undefined, endpointError: undefined };
    const wrappedEndpoint = {
      [method](value) {
        try { return endpoint[method](value); }
        catch (error) { state.endpointError = error; throw error; }
      },
    };
    return withStreams([wrappedEndpoint, connector], () => {
      recoveryState = state;
      let primary;
      let payload;
      try {
        recoverable[sending ? "send" : "receive"](0, 1, {
          maxReconnects, reconnectDelayMs: BigInt(delay),
        });
      } catch (error) {
        payload = error?.payload;
        if (payload && Array.isArray(payload.cleanupErrors)) {
          if (payload.transferError !== undefined) {
            primary = state.endpointError ?? state.lastError ?? new Error(payload.transferError);
          }
        } else {
          primary = error;
          payload = undefined;
        }
      } finally {
        for (const handle of state.open) release(handle);
        recoveryState = undefined;
      }
      if (payload) {
        for (let i = state.cleanupErrors.length; i < payload.cleanupErrors.length; i++) {
          state.cleanupErrors.push(new Error(payload.cleanupErrors[i]));
        }
        if (primary === undefined && state.cleanupErrors.length === 0) {
          primary = new Error(payload.transferError ?? "recoverable transfer failed");
        }
      }
      if (state.cleanupErrors.length) {
        const failures = primary === undefined ? state.cleanupErrors : [primary, ...state.cleanupErrors];
        throw new AggregateError(failures, "recovery connection cleanup failed", { cause: primary });
      }
      if (primary !== undefined) throw primary;
    });
  };
  return {
    execute(operation, requestJson) {
      if (handles) throw new Error("component operations cannot be reentered");
      return operations.execute(operation, requestJson);
    },
    executeWithCallbacks(operation, requestJson, callbacks) {
      if (!callbacks || typeof callbacks !== "object" || Array.isArray(callbacks)) {
        throw new TypeError("callbacks must be an object");
      }
      for (const name of ["onProgress", "isCancelled", "confirmOverwrite"]) {
        if (callbacks[name] !== undefined && typeof callbacks[name] !== "function") {
          throw new TypeError(`${name} must be a function`);
        }
      }
      return withStreams([callbacks], () => {
        const state = { failed: false, error: undefined };
        controlState = state;
        try {
          return controlled.execute(operation, requestJson, 0, !!callbacks.confirmOverwrite);
        } catch (error) {
          if (state.failed) throw state.error;
          throw error;
        } finally {
          controlState = undefined;
        }
      });
    },
    createOverlayArchive(request) {
      if (handles) throw new Error("component operations cannot be reentered");
      return JSON.parse(operations.execute("create_overlay_archive", stringifyRequest(request)));
    },
    saveOverlayArchive(request) {
      if (handles) throw new Error("component operations cannot be reentered");
      return JSON.parse(operations.execute("save_overlay_archive", stringifyRequest(request)));
    },
    combineArchives(request) {
      if (handles) throw new Error("component operations cannot be reentered");
      return JSON.parse(operations.execute("combine_archives", stringifyRequest(request)));
    },
    addOverlay(request) {
      if (handles) throw new Error("component operations cannot be reentered");
      return JSON.parse(operations.execute("add_overlay", stringifyRequest(request)));
    },
    removeOverlayEntries(request) {
      if (handles) throw new Error("component operations cannot be reentered");
      return JSON.parse(operations.execute("remove_overlay_entries", stringifyRequest(request)));
    },
    listArchiveWithOverlay(request) {
      if (handles) throw new Error("component operations cannot be reentered");
      return JSON.parse(operations.execute("list_archive_with_overlay", stringifyRequest(request)));
    },
    readCustomMetadataWithOverlay(request) {
      if (handles) throw new Error("component operations cannot be reentered");
      return JSON.parse(operations.execute("read_custom_metadata_with_overlay", stringifyRequest(request)));
    },
    updateOverlayCustomMetadata(request) {
      if (handles) throw new Error("component operations cannot be reentered");
      return JSON.parse(operations.execute("update_overlay_custom_metadata", stringifyRequest(request)));
    },
    diffArchive(request) {
      if (handles) throw new Error("component operations cannot be reentered");
      return JSON.parse(operations.execute("diff_archive", stringifyRequest(request)));
    },
    updateCommitDetails(request) {
      if (handles) throw new Error("component operations cannot be reentered");
      return JSON.parse(operations.execute("update_commit_details", stringifyRequest(request)));
    },
    changeEncryptionForCommits(request) {
      if (handles) throw new Error("component operations cannot be reentered");
      return JSON.parse(operations.execute("change_encryption_for_commits", stringifyRequest(request)));
    },
    removeArchiveCommits(archive, commits, { output, password, passwords } = {}) {
      if (handles) throw new Error("component operations cannot be reentered");
      const [defaultPassword, entries] = passwordOptions(password, passwords);
      return operations.removeArchiveCommits(
        archive, commits, output ?? undefined, defaultPassword, entries,
      );
    },
    renameArchiveEntries(archive, renames, { base, password, passwords, aead, encryptionScope } = {}) {
      if (handles) throw new Error("component operations cannot be reentered");
      if (typeof archive !== "string" || (base != null && typeof base !== "string")) {
        throw new TypeError("archive and base must be strings");
      }
      if (!Array.isArray(renames) || renames.length === 0 || !Array.from(renames).every(
        (pair) => pair !== null && typeof pair === "object"
          && typeof pair.from === "string" && typeof pair.to === "string",
      )) throw new TypeError("renames must be a nonempty array of {from, to} string pairs");
      if (aead != null && !["aes-256-gcm", "chacha20-poly1305"].includes(aead)) {
        throw new TypeError("invalid aead");
      }
      if (encryptionScope != null && !["data", "header", "header-and-data"].includes(encryptionScope)) {
        throw new TypeError("invalid encryption scope");
      }
      const [defaultPassword, entries] = passwordOptions(password, passwords);
      return operations.renameArchiveEntries(
        archive, renames.map(({ from, to }) => ({ source: from, destination: to })),
        base ?? undefined, defaultPassword, entries,
        aead ?? undefined, encryptionScope ?? undefined,
      );
    },
    sendRecoverableStream(source, connector, options = {}) {
      return recover(source, connector, options, true);
    },
    receiveRecoverableStream(destination, connector, options = {}) {
      return recover(destination, connector, options, false);
    },
    openCompressedStream(transport, {
      readable = typeof transport?.read === "function",
      writable = typeof transport?.write === "function",
      legacy = false,
      nextWrite,
      nextRead,
    } = {}) {
      if (typeof readable !== "boolean" || typeof writable !== "boolean" || typeof legacy !== "boolean") {
        throw new TypeError("readable, writable and legacy must be booleans");
      }
      if (readable && typeof transport?.read !== "function") {
        throw new TypeError("readable transport must provide read");
      }
      if (writable && (typeof transport?.write !== "function" || typeof transport?.flush !== "function")) {
        throw new TypeError("writable transport must provide write and flush");
      }
      const blockId = (id) => {
        if (id == null) return undefined;
        if (!(id.streamId instanceof Uint8Array) || id.streamId.length !== 16
            || !Number.isInteger(id.blockIndex) || id.blockIndex < 0 || id.blockIndex > 0xffffffff) {
          throw new TypeError("block ID requires 16 streamId bytes and a u32 blockIndex");
        }
        return id;
      };
      const resource = withStreams([transport], () => operations.openCompressedStream(
        0, readable, writable, legacy, blockId(nextWrite), blockId(nextRead),
      ));
      let closed = false;
      let flushFailed = false;
      const invoke = (run) => withStreams([transport], () => {
        if (closed) throw new Error("compressed stream is closed");
        return run();
      });
      return {
        read(maxBytes) {
          if (!Number.isInteger(maxBytes) || maxBytes < 0 || maxBytes > 0xffffffff) {
            throw new RangeError("maxBytes must be a u32");
          }
          return invoke(() => resource.read(maxBytes));
        },
        write(bytes) {
          if (!(bytes instanceof Uint8Array)) throw new TypeError("bytes must be a Uint8Array");
          return invoke(() => {
            if (flushFailed) throw new Error("transport flush failed; resume on a new stream");
            return resource.write(bytes);
          });
        },
        flush() {
          return invoke(() => {
            if (flushFailed) throw new Error("transport flush failed; resume on a new stream");
            resource.flush();
            if (writable) {
              try {
                if (transport.flush() !== undefined) throw new Error("invalid synchronous flush result");
              } catch (error) {
                flushFailed = true;
                throw error;
              }
            }
          });
        },
        lastWrittenBlock() { return invoke(() => resource.lastWrittenBlock()); },
        lastReadBlock() { return invoke(() => resource.lastReadBlock()); },
        nextWriteBlock() { return invoke(() => resource.nextWriteBlock()); },
        close() {
          return withStreams([transport], () => {
            if (!closed) {
              resource[Symbol.dispose || Symbol.for("dispose")]();
              closed = true;
            }
          });
        },
      };
    },
    inspectArchiveStream(archive, operation, options, callbacks) {
      if (callbacks === undefined) {
        return withStreams([archive], () =>
          JSON.parse(bounded.inspectReader(0, operation, stringifyRequest(options))));
      }
      if (!callbacks || typeof callbacks !== "object" || Array.isArray(callbacks)) {
        throw new TypeError("callbacks must be an object");
      }
      for (const name of ["onProgress", "isCancelled"]) {
        if (callbacks[name] !== undefined && typeof callbacks[name] !== "function") {
          throw new TypeError(`${name} must be a function`);
        }
      }
      if (callbacks.confirmOverwrite !== undefined) {
        throw new TypeError("overwrite callbacks are not supported for bounded readers");
      }
      return withStreams([archive, callbacks], () => {
        const state = { failed: false, error: undefined };
        controlState = state;
        try {
          return JSON.parse(bounded.inspectReaderWithControls(0, operation, stringifyRequest(options), 1));
        } catch (error) {
          if (state.failed) throw state.error;
          throw error;
        } finally {
          controlState = undefined;
        }
      });
    },
    createFromStreams(archive, inputs, {
      encoding_options: encoding = {},
      password,
      aead = "aes-256-gcm",
      encryption_scope = "header-and-data",
      directories,
      entries,
      entry_metadata,
    } = {}) {
      if (Array.isArray(entry_metadata)) {
        for (const metadata of entry_metadata) {
          if (metadata && typeof metadata === "object") {
            for (const field of ["owner", "group", "permissions", "modified_unix_millis",
              "created_unix_millis", "accessed_unix_millis"]) {
              const value = metadata[field];
              if (value != null && !Number.isSafeInteger(value)) {
                throw new TypeError(`${field} must be a safe integer`);
              }
            }
          }
        }
      }
      const streams = [archive, ...inputs.map((input) => input.reader)];
      const [passwordBytes] = passwordOptions(password);
      const options = {
        blockSize: encoding.block_size ?? 8 * 1024 * 1024,
        compressionLevel: encoding.compression_level ?? 3,
        encryption: passwordBytes === undefined ? undefined : {
          password: passwordBytes, algorithm: aead, scope: encryption_scope,
        },
      };
      return withStreams(streams, () => operations.createFromStreamsBytes(
        0, inputs.map(({ path }, index) => ({ path, handle: index + 1 })), options,
        JSON.stringify({ directories, entries, entry_metadata }),
      ));
    },
    extractToStream(archive, path, output, { password, passwords = {}, to } = {}) {
      const [defaultPassword, entries] = passwordOptions(password, passwords);
      return withStreams([archive, output], () => operations.extractToStreamBytes(
        0, path, 1, defaultPassword, entries,
        to,
      ));
    },
  };
}
