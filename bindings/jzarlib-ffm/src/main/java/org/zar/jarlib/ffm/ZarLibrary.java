package org.zar.jarlib.ffm;

import java.lang.foreign.Arena;
import java.lang.foreign.AddressLayout;
import java.lang.foreign.FunctionDescriptor;
import java.lang.foreign.Linker;
import java.lang.foreign.MemoryLayout;
import java.lang.foreign.MemorySegment;
import java.lang.foreign.SymbolLookup;
import java.lang.foreign.ValueLayout;
import java.lang.invoke.MethodHandle;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.IOException;
import java.nio.channels.SeekableByteChannel;
import java.nio.file.Path;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.UUID;

/** Java 21+ FFM binding to the czarlib JSON operation API. */
public final class ZarLibrary {
    /** Identifies the kind of progress reported by a native operation. */
    public enum ProgressEvent {
        /** A human-readable status message; the value is unused. */
        MESSAGE,
        /** Completed work advanced by {@code value}. */
        ADVANCE,
        /** The estimated total amount of work is {@code value}. */
        TOTAL,
        /**
         * A new phase started; {@code message} names it and {@code value} is its total.
         */
        START_PHASE,
        /**
         * Progress reset for a phase; {@code message} names it and {@code value} is its
         * total.
         */
        RESET_PHASE,
        /** An input summary whose {@code message} contains a JSON object. */
        INPUT_SUMMARY,
        /** An extraction summary whose {@code message} contains a JSON object. */
        EXTRACTION_SUMMARY,
        /** A nonfatal warning described by {@code message}. */
        WARNING
    }

    /** Specifies how an operation should handle an existing output path. */
    public enum OverwriteDecision {
        /** Overwrite this path. */
        YES,
        /** Skip this path. */
        NO,
        /** Overwrite this path and all subsequent conflicts without asking again. */
        ALWAYS,
        /** Skip this path and all subsequent conflicts without asking again. */
        NEVER
    }

    /** Receives progress events from a native operation. */
    @FunctionalInterface
    public interface ProgressCallback {
        /**
         * Handles one progress event.
         * 
         * @param event   the event kind
         * @param message the event message, which may be empty or contain JSON
         * @param value   the operation-dependent event value
         * @throws Exception if callback processing fails and the operation should stop
         */
        void onProgress(ProgressEvent event, String message, long value) throws Exception;
    }

    /** Polls whether a native operation should cancel cooperatively. */
    @FunctionalInterface
    public interface CancellationCallback {
        /**
         * Returns whether cancellation was requested.
         * 
         * @return {@code true} to cancel at the next I/O boundary
         * @throws Exception if callback processing fails and the operation should stop
         */
        boolean isCancelled() throws Exception;
    }

    /** Answers an overwrite prompt from a native operation. */
    @FunctionalInterface
    public interface OverwriteCallback {
        /**
         * Chooses how to handle an existing output path.
         * 
         * @param prompt the native overwrite prompt
         * @return the overwrite decision
         * @throws Exception if callback processing fails and the operation should stop
         */
        OverwriteDecision confirm(String prompt) throws Exception;
    }

    /**
     * Groups optional operation callbacks. Callbacks may run concurrently on native
     * worker threads and must be thread-safe; any callback may be null.
     * 
     * @param onProgress       the progress callback, or null
     * @param isCancelled      the cooperative cancellation callback, or null
     * @param confirmOverwrite the overwrite callback, or null
     */
    public record ArchiveCallbacks(ProgressCallback onProgress, CancellationCallback isCancelled,
            OverwriteCallback confirmOverwrite) {
    }

    private static final AddressLayout ADDRESS = ValueLayout.ADDRESS;
    private static final Linker LINKER = Linker.nativeLinker();
    private static final Arena LIBRARY_ARENA = Arena.ofShared();
    private static final SymbolLookup SYMBOLS = loadLibrary();
    private static final MethodHandle EXECUTE = downcall(
            "czarlib_execute_json",
            FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS, ADDRESS, ADDRESS, ADDRESS));
    private static final MethodHandle FREE = downcall(
            "czarlib_string_free",
            FunctionDescriptor.ofVoid(ADDRESS));

    private ZarLibrary() {
    }

    private static SymbolLookup loadLibrary() {
        String configured = System.getProperty("zar.library");
        Path library = configured == null || configured.isBlank()
                ? Path.of("..", "..", "target", "release", System.mapLibraryName("czarlib"))
                        .toAbsolutePath()
                : Path.of(configured).toAbsolutePath();
        return SymbolLookup.libraryLookup(library, LIBRARY_ARENA);
    }

    static MethodHandle downcall(String symbol, FunctionDescriptor descriptor) {
        MemorySegment address = SYMBOLS.find(symbol)
                .orElseThrow(() -> new ExceptionInInitializerError(
                        "missing czarlib symbol: " + symbol));
        return LINKER.downcallHandle(address, descriptor);
    }

    static void freeString(MemorySegment string) throws Throwable {
        FREE.invokeExact(string);
    }

    /**
     * A named archive entry read incrementally from a caller-owned stream.
     * 
     * @param path   the canonical archive-relative entry path
     * @param stream the source stream, which remains owned by the caller
     */
    public record StreamInput(String path, InputStream stream) {
        /**
         * Validates a named stream input.
         * 
         * @param path   the canonical archive-relative entry path
         * @param stream the source stream
         */
        public StreamInput {
            Objects.requireNonNull(path, "path");
            Objects.requireNonNull(stream, "stream");
        }
    }

    /**
     * Creates an archive in a seekable read/write channel from incremental inputs.
     * The channel must be empty and positioned at zero. Resources remain
     * caller-owned.
     * Options may be null or a JSON object accepted by czarlib.
     * 
     * @param archive     the empty read/write channel positioned at zero
     * @param inputs      the named entry streams to consume
     * @param optionsJson the czarlib streaming options, or null for defaults
     * @throws ZarException if archive creation or the native FFM call fails
     */
    public static void createArchiveFromReaders(SeekableByteChannel archive,
            List<StreamInput> inputs, String optionsJson) throws ZarException {
        StreamSupport.create(archive, inputs, optionsJson);
    }

    /**
     * Extracts one entry into a caller-owned output stream and returns its byte
     * count.
     * The archive channel must be readable and seekable. No resource is closed or
     * flushed.
     * 
     * @param archive     the readable, seekable archive channel
     * @param path        the canonical archive-relative entry path
     * @param output      the destination stream
     * @param optionsJson the czarlib extraction options, or null for defaults
     * @return the number of extracted bytes
     * @throws ZarException if extraction or the native FFM call fails
     */
    public static long extractSingleFileToWriter(SeekableByteChannel archive, String path,
            OutputStream output, String optionsJson) throws ZarException {
        return StreamSupport.extract(archive, path, output, optionsJson);
    }

    /**
     * Performs a bounded archive operation on an unchanged, caller-owned channel.
     * The channel position is not preserved; extraction requires max_total_size.
     * 
     * @param archive     the readable, seekable archive channel
     * @param operation   the bounded reader operation name
     * @param optionsJson the reader options and limits
     * @return the operation's JSON response
     * @throws ZarException if the operation or native FFM call fails
     */
    public static String inspectArchiveStream(SeekableByteChannel archive, String operation,
            String optionsJson) throws ZarException {
        return StreamSupport.inspect(archive, operation, optionsJson);
    }

    /**
     * Performs a bounded reader operation with progress and cooperative
     * cancellation.
     * Reported archive bytes include repeated reads; cancellation occurs at I/O
     * boundaries.
     * 
     * @param archive     the readable, seekable archive channel
     * @param operation   the bounded reader operation name
     * @param optionsJson the reader options and limits
     * @param callbacks   optional progress and cancellation callbacks, or null;
     *                    overwrite callbacks are not supported
     * @return the operation's JSON response
     * @throws ZarException if the operation, a callback, or the native FFM call
     *                      fails
     */
    public static String inspectArchiveStream(SeekableByteChannel archive, String operation,
            String optionsJson, ArchiveCallbacks callbacks) throws ZarException {
        return StreamSupport.inspect(archive, operation, optionsJson, callbacks);
    }

    /**
     * A fresh bidirectional connection, owned and closed by the recovery operation.
     */
    public interface RecoveryConnection extends AutoCloseable {
        /**
         * Returns the connection's inbound stream.
         * 
         * @return the stream from which the peer's bytes are read
         */
        InputStream input();

        /**
         * Returns the connection's outbound stream.
         * 
         * @return the stream to which the peer's bytes are written
         */
        OutputStream output();

        /**
         * Closes this connection and its resources.
         * 
         * @throws IOException if closing the connection fails
         */
        @Override
        void close() throws IOException;
    }

    /** Creates fresh connections for initial transfer and reconnection attempts. */
    @FunctionalInterface
    public interface RecoveryConnector {
        /**
         * Opens a new connection to the same authenticated peer.
         * 
         * @return a fresh bidirectional connection
         * @throws IOException if the connection cannot be opened
         */
        RecoveryConnection connect() throws IOException;
    }

    /**
     * Configures recoverable stream reconnects.
     * 
     * @param maxReconnects        the maximum number of reconnect attempts
     * @param reconnectDelayMillis the delay between attempts in milliseconds
     */
    public record StreamRecoveryOptions(int maxReconnects, long reconnectDelayMillis) {
        /**
         * Validates recovery options.
         * 
         * @param maxReconnects        the maximum number of reconnect attempts
         * @param reconnectDelayMillis the delay between attempts in milliseconds
         * @throws IllegalArgumentException if either value is negative
         */
        public StreamRecoveryOptions {
            if (maxReconnects < 0 || reconnectDelayMillis < 0)
                throw new IllegalArgumentException("recovery options must be nonnegative");
        }

        /**
         * Returns the default of three reconnects with a 100 ms delay.
         * 
         * @return the default recovery options
         */
        public static StreamRecoveryOptions defaults() {
            return new StreamRecoveryOptions(3, 100);
        }
    }

    /** Explicitly identifies a retryable connector or transport failure. */
    public enum RecoveryErrorKind {
        /** The peer closed the connection before the expected data arrived. */
        UNEXPECTED_EOF,
        /** The transport pipe was closed by the peer. */
        BROKEN_PIPE,
        /** The connection was aborted. */
        CONNECTION_ABORTED,
        /** The peer reset the connection. */
        CONNECTION_RESET,
        /** The peer refused the connection. */
        CONNECTION_REFUSED,
        /** The transport is not connected. */
        NOT_CONNECTED,
        /** The transport operation timed out. */
        TIMED_OUT,
        /** A nonblocking transport operation would block. */
        WOULD_BLOCK
    }

    /** An I/O exception with an explicit recoverable failure classification. */
    public static final class RecoveryException extends IOException {
        /** The retryable failure classification. */
        private final RecoveryErrorKind kind;

        /**
         * Creates a classified recovery exception.
         * 
         * @param kind    the retryable failure classification
         * @param message the detail message
         */
        public RecoveryException(RecoveryErrorKind kind, String message) {
            super(message);
            this.kind = Objects.requireNonNull(kind, "kind");
        }

        /**
         * Creates a classified recovery exception with a cause.
         * 
         * @param kind    the retryable failure classification
         * @param message the detail message
         * @param cause   the underlying cause
         */
        public RecoveryException(RecoveryErrorKind kind, String message, Throwable cause) {
            super(message, cause);
            this.kind = Objects.requireNonNull(kind, "kind");
        }

        /**
         * Returns the failure classification used to determine retry behavior.
         * 
         * @return the retryable failure classification
         */
        public RecoveryErrorKind kind() {
            return kind;
        }
    }

    /**
     * Sends without closing the source; each connection is closed by the operation.
     * 
     * @param source    the caller-owned source stream
     * @param connector the factory for fresh peer connections
     * @param options   the reconnect limit and delay
     * @throws IOException  if transport, connector, or connection cleanup fails
     * @throws ZarException if the native recovery operation fails
     */
    public static void sendRecoverableStream(InputStream source, RecoveryConnector connector,
            StreamRecoveryOptions options) throws IOException, ZarException {
        RecoveryStreamSupport.transfer(Objects.requireNonNull(source, "source"), null, connector, options);
    }

    /**
     * Sends using the default recovery options without closing the source.
     * 
     * @param source    the caller-owned source stream
     * @param connector the factory for fresh peer connections
     * @throws IOException  if transport, connector, or connection cleanup fails
     * @throws ZarException if the native recovery operation fails
     */
    public static void sendRecoverableStream(InputStream source, RecoveryConnector connector)
            throws IOException, ZarException {
        sendRecoverableStream(source, connector, StreamRecoveryOptions.defaults());
    }

    /**
     * Receives without flushing or closing the destination.
     * 
     * @param destination the caller-owned destination stream
     * @param connector   the factory for fresh peer connections
     * @param options     the reconnect limit and delay
     * @throws IOException  if transport, connector, or connection cleanup fails
     * @throws ZarException if the native recovery operation fails
     */
    public static void receiveRecoverableStream(OutputStream destination, RecoveryConnector connector,
            StreamRecoveryOptions options) throws IOException, ZarException {
        RecoveryStreamSupport.transfer(null, Objects.requireNonNull(destination, "destination"), connector, options);
    }

    /**
     * Receives using the default recovery options without flushing or closing the
     * destination.
     * 
     * @param destination the caller-owned destination stream
     * @param connector   the factory for fresh peer connections
     * @throws IOException  if transport, connector, or connection cleanup fails
     * @throws ZarException if the native recovery operation fails
     */
    public static void receiveRecoverableStream(OutputStream destination, RecoveryConnector connector)
            throws IOException, ZarException {
        receiveRecoverableStream(destination, connector, StreamRecoveryOptions.defaults());
    }

    /**
     * A transport-direction identifier and its unsigned 32-bit block index.
     * 
     * @param streamId   the UUID representing the 16 raw stream ID bytes in network
     *                   order
     * @param blockIndex the unsigned 32-bit block index stored in a long
     */
    public record StreamBlockId(UUID streamId, long blockIndex) {
        /**
         * Validates a stream block checkpoint.
         * 
         * @param streamId   the stream identifier
         * @param blockIndex the unsigned 32-bit block index stored in a long
         * @throws IllegalArgumentException if the block index does not fit in 32
         *                                  unsigned bits
         */
        public StreamBlockId {
            Objects.requireNonNull(streamId, "streamId");
            if (blockIndex < 0 || blockIndex > 0xffff_ffffL)
                throw new IllegalArgumentException("blockIndex must fit in an unsigned 32-bit integer");
        }
    }

    /**
     * Compressed transport over caller-owned streams. Close does not flush or close
     * them.
     * Calls are serialized and callbacks must not reenter this object.
     */
    public static final class CompressedStream implements AutoCloseable {
        private final CompressedStreamSupport support;
        private final boolean readable;
        private final boolean writable;

        /**
         * Creates a non-legacy compressed transport without resume checkpoints.
         * 
         * @param input  the caller-owned input stream, or null for a write-only
         *               transport
         * @param output the caller-owned output stream, or null for a read-only
         *               transport
         * @throws ZarException if native transport creation fails
         */
        public CompressedStream(InputStream input, OutputStream output) throws ZarException {
            this(input, output, false, null, null);
        }

        /**
         * Creates a compressed transport, optionally in legacy mode or at resume
         * checkpoints.
         * 
         * @param input     the caller-owned input stream, or null for a write-only
         *                  transport
         * @param output    the caller-owned output stream, or null for a read-only
         *                  transport
         * @param legacy    whether to use the older format without block identifiers
         * @param nextWrite the next block to write, or null to use the transport
         *                  default
         * @param nextRead  the next block to read, or null to use the transport default
         * @throws ZarException if native transport creation fails
         */
        public CompressedStream(InputStream input, OutputStream output, boolean legacy,
                StreamBlockId nextWrite, StreamBlockId nextRead) throws ZarException {
            support = new CompressedStreamSupport(input, output, legacy, nextWrite, nextRead);
            readable = input != null;
            writable = output != null;
        }

        /**
         * Reads bytes, returning -1 at EOF, or 0 for an empty request.
         * 
         * @param bytes  the destination array
         * @param offset the starting offset in the array
         * @param length the maximum number of bytes to read
         * @return the number of bytes read, -1 at EOF, or 0 for an empty request
         * @throws IOException  if the transport is not readable or an I/O operation
         *                      fails
         * @throws ZarException if the native transport call fails
         */
        public int read(byte[] bytes, int offset, int length) throws IOException, ZarException {
            return support.read(bytes, offset, length);
        }

        /**
         * Writes all bytes or throws; failures may leave partial transport output.
         * 
         * @param bytes  the source array
         * @param offset the starting offset in the array
         * @param length the number of bytes to write
         * @throws IOException  if the transport is not writable or an I/O operation
         *                      fails
         * @throws ZarException if the native transport call fails
         */
        public void write(byte[] bytes, int offset, int length) throws IOException, ZarException {
            support.write(bytes, offset, length);
        }

        /**
         * Flushes pending transport output without closing caller-owned streams.
         * 
         * @throws IOException  if the transport flush fails
         * @throws ZarException if the native transport call fails
         */
        public void flush() throws IOException, ZarException {
            support.flush();
        }

        /**
         * Returns the last block completely written to the transport.
         * 
         * @return the checkpoint, or null if none is available
         * @throws IOException  if obtaining the checkpoint fails
         * @throws ZarException if the native transport call fails
         */
        public StreamBlockId lastWrittenBlock() throws IOException, ZarException {
            return support.blockId(0);
        }

        /**
         * Returns the last block completely read from the transport.
         * 
         * @return the checkpoint, or null if none is available
         * @throws IOException  if obtaining the checkpoint fails
         * @throws ZarException if the native transport call fails
         */
        public StreamBlockId lastReadBlock() throws IOException, ZarException {
            return support.blockId(1);
        }

        /**
         * Returns the next block to be written.
         * 
         * @return the checkpoint, or null if none is available
         * @throws IOException  if obtaining the checkpoint fails
         * @throws ZarException if the native transport call fails
         */
        public StreamBlockId nextWriteBlock() throws IOException, ZarException {
            return support.blockId(2);
        }

        /**
         * Returns an input view whose close also closes this wrapper.
         * 
         * @return the input stream view
         * @throws IllegalStateException if this transport is not readable
         */
        public InputStream inputStream() {
            if (!readable)
                throw new IllegalStateException("transport is not readable");
            return new InputStream() {
                @Override
                public int read() throws IOException {
                    byte[] value = new byte[1];
                    return read(value, 0, 1) < 0 ? -1 : Byte.toUnsignedInt(value[0]);
                }

                @Override
                public int read(byte[] bytes, int offset, int length) throws IOException {
                    try {
                        return CompressedStream.this.read(bytes, offset, length);
                    } catch (ZarException e) {
                        throw new IOException("compressed stream read failed", e);
                    }
                }

                @Override
                public void close() throws IOException {
                    CompressedStream.this.close();
                }
            };
        }

        /**
         * Returns an output view whose close also closes this wrapper, without flushing
         * it.
         * 
         * @return the output stream view
         * @throws IllegalStateException if this transport is not writable
         */
        public OutputStream outputStream() {
            if (!writable)
                throw new IllegalStateException("transport is not writable");
            return new OutputStream() {
                @Override
                public void write(int value) throws IOException {
                    write(new byte[] { (byte) value }, 0, 1);
                }

                @Override
                public void write(byte[] bytes, int offset, int length) throws IOException {
                    try {
                        CompressedStream.this.write(bytes, offset, length);
                    } catch (ZarException e) {
                        throw new IOException("compressed stream write failed", e);
                    }
                }

                @Override
                public void flush() throws IOException {
                    try {
                        CompressedStream.this.flush();
                    } catch (ZarException e) {
                        throw new IOException("compressed stream flush failed", e);
                    }
                }

                @Override
                public void close() throws IOException {
                    CompressedStream.this.close();
                }
            };
        }

        /**
         * Releases native resources without flushing or closing caller-owned streams.
         * 
         * @throws IOException if native cleanup fails
         */
        @Override
        public void close() throws IOException {
            support.close();
        }
    }

    /**
     * Executes an operation with a JSON object request and returns its JSON
     * response. All operation names and fields match the czarlib C API.
     * 
     * @param operation   the czarlib operation name
     * @param requestJson the operation's JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request, archive operation, or native FFM call
     *                      fails
     */
    public static String executeJson(String operation, String requestJson)
            throws ZarException {
        Objects.requireNonNull(operation, "operation");
        Objects.requireNonNull(requestJson, "requestJson");
        if (operation.isEmpty() || operation.indexOf('\0') >= 0
                || requestJson.indexOf('\0') >= 0) {
            throw new ZarException("operation and request must be non-empty C-compatible strings");
        }

        try (Arena arena = Arena.ofConfined()) {
            MemorySegment responseSlot = arena.allocate(ADDRESS);
            MemorySegment errorSlot = arena.allocate(ADDRESS);
            responseSlot.set(ADDRESS, 0, MemorySegment.NULL);
            errorSlot.set(ADDRESS, 0, MemorySegment.NULL);
            int status = (int) EXECUTE.invokeExact(
                    arena.allocateFrom(operation),
                    arena.allocateFrom(requestJson),
                    responseSlot,
                    errorSlot);
            MemorySegment response = responseSlot.get(ADDRESS, 0);
            MemorySegment error = errorSlot.get(ADDRESS, 0);
            try {
                if (status == 0) {
                    if (response.equals(MemorySegment.NULL)) {
                        throw new ZarException("czarlib returned success without a response");
                    }
                    return response.reinterpret(Long.MAX_VALUE).getString(0);
                }
                String message = error.equals(MemorySegment.NULL)
                        ? "czarlib operation failed without an error message"
                        : error.reinterpret(Long.MAX_VALUE).getString(0);
                throw new ZarException(switch (status) {
                    case 1 -> message;
                    case 2 -> "czarlib rejected its arguments or could not allocate output";
                    case 3 -> "czarlib caught a Rust panic: " + message;
                    default -> "czarlib returned unknown status " + status + ": " + message;
                });
            } finally {
                if (!response.equals(MemorySegment.NULL)) {
                    FREE.invokeExact(response);
                }
                if (!error.equals(MemorySegment.NULL)) {
                    FREE.invokeExact(error);
                }
            }
        } catch (ZarException exception) {
            throw exception;
        } catch (Throwable throwable) {
            throw new ZarException("FFM call to czarlib failed", throwable);
        }
    }

    /**
     * Executes an operation with progress, cooperative cancellation and overwrite
     * callbacks.
     * 
     * @param operation   the czarlib operation name
     * @param requestJson the operation's JSON request object
     * @param callbacks   the thread-safe callbacks to invoke during the operation
     * @return the operation's JSON response
     * @throws ZarException if the request, a callback, or the native operation
     *                      fails
     */
    public static String executeJson(String operation, String requestJson, ArchiveCallbacks callbacks)
            throws ZarException {
        return ControlSupport.execute(operation, requestJson, callbacks);
    }

    /**
     * Executes the {@code create_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String createArchive(String requestJson) throws ZarException {
        return executeJson("create_archive", requestJson);
    }

    /**
     * Executes the {@code add_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String addArchive(String requestJson) throws ZarException {
        return executeJson("add_archive", requestJson);
    }

    /**
     * Executes the {@code export_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String exportArchive(String requestJson) throws ZarException {
        return executeJson("export_archive", requestJson);
    }

    /**
     * Executes the {@code add_overlay} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String addOverlay(String requestJson) throws ZarException {
        return executeJson("add_overlay", requestJson);
    }

    /**
     * Executes the {@code create_overlay_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String createOverlayArchive(String requestJson) throws ZarException {
        return executeJson("create_overlay_archive", requestJson);
    }

    /**
     * Executes the {@code save_overlay_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String saveOverlayArchive(String requestJson) throws ZarException {
        return executeJson("save_overlay_archive", requestJson);
    }

    /**
     * Executes the {@code combine_archives} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String combineArchives(String requestJson) throws ZarException {
        return executeJson("combine_archives", requestJson);
    }

    /**
     * Executes the {@code remove_overlay_entries} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String removeOverlayEntries(String requestJson) throws ZarException {
        return executeJson("remove_overlay_entries", requestJson);
    }

    /**
     * Executes the {@code list_archive_with_overlay} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String listArchiveWithOverlay(String requestJson) throws ZarException {
        return executeJson("list_archive_with_overlay", requestJson);
    }

    /**
     * Executes the {@code read_custom_metadata_with_overlay} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String readCustomMetadataWithOverlay(String requestJson) throws ZarException {
        return executeJson("read_custom_metadata_with_overlay", requestJson);
    }

    /**
     * Executes the {@code update_overlay_custom_metadata} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String updateOverlayCustomMetadata(String requestJson) throws ZarException {
        return executeJson("update_overlay_custom_metadata", requestJson);
    }

    /**
     * Executes the {@code remove_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String removeArchive(String requestJson) throws ZarException {
        return executeJson("remove_archive", requestJson);
    }

    /**
     * A pair of canonical archive-relative paths.
     * 
     * @param from the existing entry path
     * @param to   the replacement entry path
     */
    public record ArchiveRename(String from, String to) {
        /**
         * Validates an archive entry rename.
         * 
         * @param from the existing entry path
         * @param to   the replacement entry path
         */
        public ArchiveRename {
            Objects.requireNonNull(from, "from");
            Objects.requireNonNull(to, "to");
        }
    }

    /**
     * Moves entries in one commit, optionally against an overlay base.
     * A non-null password unlocks history and encrypts the new commit;
     * passwords overrides it for individual history commits. Passwords may
     * contain arbitrary bytes; callers own and must clear their arrays.
     * 
     * @param archive         the archive to modify
     * @param renames         the entry paths to move
     * @param base            the optional overlay base archive
     * @param password        the optional default history password and new-commit
     *                        password
     * @param passwords       per-commit history passwords keyed by commit ID
     * @param aead            the optional AEAD algorithm, or null for the default
     * @param encryptionScope the optional encryption scope, or null for the default
     * @throws ZarException if the rename or native FFM call fails
     */
    public static void renameArchiveEntries(Path archive, List<ArchiveRename> renames, Path base,
            byte[] password, Map<String, byte[]> passwords, String aead, String encryptionScope)
            throws ZarException {
        Objects.requireNonNull(archive, "archive");
        var pairs = List.copyOf(renames);
        var passwordEntries = Map.copyOf(passwords);
        var size = (ValueLayout) LINKER.canonicalLayouts().get("size_t");
        var renameLayout = MemoryLayout.structLayout(ADDRESS.withName("from"), ADDRESS.withName("to"));
        var bytesLayout = MemoryLayout.structLayout(ADDRESS.withName("data"), size.withName("length"));
        var entryLayout = MemoryLayout.structLayout(ADDRESS.withName("commit"), bytesLayout.withName("password"));
        long passwordOffset = entryLayout.byteOffset(MemoryLayout.PathElement.groupElement("password"));
        List<MemorySegment> secrets = new ArrayList<>();
        try (Arena arena = Arena.ofConfined()) {
            try {
                MemorySegment items = pairs.isEmpty() ? MemorySegment.NULL : arena.allocate(renameLayout, pairs.size());
                for (int i = 0; i < pairs.size(); i++) {
                    var item = items.asSlice(i * renameLayout.byteSize(), renameLayout.byteSize());
                    item.set(ADDRESS, 0, strictCString(arena, pairs.get(i).from()));
                    item.set(ADDRESS, ADDRESS.byteSize(), strictCString(arena, pairs.get(i).to()));
                }
                MemorySegment defaultPassword = password == null ? MemorySegment.NULL
                        : passwordBytes(arena, bytesLayout, size, password, secrets);
                MemorySegment entries = passwordEntries.isEmpty() ? MemorySegment.NULL
                        : arena.allocate(entryLayout, passwordEntries.size());
                int index = 0;
                for (var entry : passwordEntries.entrySet()) {
                    var item = entries.asSlice(index++ * entryLayout.byteSize(), entryLayout.byteSize());
                    item.set(ADDRESS, 0, strictCString(arena, entry.getKey()));
                    var value = passwordBytes(arena, bytesLayout, size, entry.getValue(), secrets);
                    MemorySegment.copy(value, 0, item, passwordOffset, bytesLayout.byteSize());
                }
                MemorySegment source = strictCString(arena, archive.toString());
                MemorySegment basePath = base == null ? MemorySegment.NULL : strictCString(arena, base.toString());
                MemorySegment aeadName = aead == null ? MemorySegment.NULL : strictCString(arena, aead);
                MemorySegment scopeName = encryptionScope == null ? MemorySegment.NULL
                        : strictCString(arena, encryptionScope);
                var errorSlot = arena.allocate(ADDRESS);
                var call = downcall("czarlib_rename_archive_entries", FunctionDescriptor.of(
                        ValueLayout.JAVA_INT, ADDRESS, ADDRESS, size, ADDRESS, ADDRESS,
                        ADDRESS, size, ADDRESS, ADDRESS, ADDRESS));
                int status = size.byteSize() == Long.BYTES
                        ? (int) call.invokeExact(source, items, (long) pairs.size(), basePath,
                                defaultPassword, entries, (long) passwordEntries.size(), aeadName, scopeName, errorSlot)
                        : (int) call.invokeExact(source, items, pairs.size(), basePath,
                                defaultPassword, entries, passwordEntries.size(), aeadName, scopeName, errorSlot);
                MemorySegment error = errorSlot.get(ADDRESS, 0);
                try {
                    if (status != 0) {
                        String message = error.equals(MemorySegment.NULL)
                                ? "czarlib rename failed with status " + status
                                : error.reinterpret(Long.MAX_VALUE).getString(0);
                        throw new ZarException(message);
                    }
                } finally {
                    if (!error.equals(MemorySegment.NULL))
                        FREE.invokeExact(error);
                }
            } finally {
                for (var secret : secrets)
                    secret.fill((byte) 0);
            }
        } catch (ZarException e) {
            throw e;
        } catch (Throwable e) {
            throw new ZarException("FFM archive rename failed", e);
        }
    }

    /**
     * Executes the {@code read_custom_metadata} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String readCustomMetadata(String requestJson) throws ZarException {
        return executeJson("read_custom_metadata", requestJson);
    }

    /**
     * Executes the {@code update_custom_metadata} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String updateCustomMetadata(String requestJson) throws ZarException {
        return executeJson("update_custom_metadata", requestJson);
    }

    /**
     * Executes the {@code join_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String joinArchive(String requestJson) throws ZarException {
        return executeJson("join_archive", requestJson);
    }

    /**
     * Executes the {@code undo_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String undoArchive(String requestJson) throws ZarException {
        return executeJson("undo_archive", requestJson);
    }

    /**
     * Removes selected commit IDs. A null output replaces the source archive.
     * Returns whether all retained headers were replay-validated. Passwords may
     * contain arbitrary bytes; callers own and must clear their own arrays.
     * 
     * @param archive   the source archive
     * @param commits   the commit IDs to remove
     * @param output    the destination archive, or null to replace the source
     * @param password  the optional default history password
     * @param passwords per-commit history passwords keyed by commit ID
     * @return whether all retained headers were replay-validated
     * @throws ZarException if commit removal or the native FFM call fails
     */
    public static boolean removeArchiveCommits(Path archive, List<String> commits, Path output,
            byte[] password, Map<String, byte[]> passwords) throws ZarException {
        Objects.requireNonNull(archive, "archive");
        var ids = List.copyOf(commits);
        var passwordEntries = Map.copyOf(passwords);
        var size = (ValueLayout) LINKER.canonicalLayouts().get("size_t");
        var bytesLayout = MemoryLayout.structLayout(ADDRESS.withName("data"), size.withName("length"));
        var entryLayout = MemoryLayout.structLayout(ADDRESS.withName("commit"), bytesLayout.withName("password"));
        long passwordOffset = entryLayout.byteOffset(MemoryLayout.PathElement.groupElement("password"));
        List<MemorySegment> secrets = new ArrayList<>();
        try (Arena arena = Arena.ofConfined()) {
            try {
                MemorySegment commitArray = ids.isEmpty() ? MemorySegment.NULL : arena.allocate(ADDRESS, ids.size());
                for (int i = 0; i < ids.size(); i++) {
                    commitArray.setAtIndex(ADDRESS, i, strictCString(arena, ids.get(i)));
                }
                MemorySegment defaultPassword = password == null ? MemorySegment.NULL
                        : passwordBytes(arena, bytesLayout, size, password, secrets);
                MemorySegment entries = passwordEntries.isEmpty() ? MemorySegment.NULL
                        : arena.allocate(entryLayout, passwordEntries.size());
                int index = 0;
                for (var entry : passwordEntries.entrySet()) {
                    var item = entries.asSlice(index++ * entryLayout.byteSize(), entryLayout.byteSize());
                    item.set(ADDRESS, 0, strictCString(arena, Objects.requireNonNull(entry.getKey())));
                    var value = passwordBytes(arena, bytesLayout, size,
                            Objects.requireNonNull(entry.getValue()), secrets);
                    MemorySegment.copy(value, 0, item, passwordOffset, bytesLayout.byteSize());
                }
                var result = arena.allocate(ValueLayout.JAVA_INT);
                var errorSlot = arena.allocate(ADDRESS);
                var call = downcall("czarlib_remove_archive_commits", FunctionDescriptor.of(
                        ValueLayout.JAVA_INT, ADDRESS, ADDRESS, size, ADDRESS, ADDRESS,
                        ADDRESS, size, ADDRESS, ADDRESS));
                var source = strictCString(arena, archive.toString());
                var destination = output == null ? MemorySegment.NULL : strictCString(arena, output.toString());
                int status = size.byteSize() == Long.BYTES
                        ? (int) call.invokeExact(source, commitArray, (long) ids.size(), destination,
                                defaultPassword, entries, (long) passwordEntries.size(), result, errorSlot)
                        : (int) call.invokeExact(source, commitArray, ids.size(), destination,
                                defaultPassword, entries, passwordEntries.size(), result, errorSlot);
                MemorySegment error = errorSlot.get(ADDRESS, 0);
                try {
                    if (status != 0) {
                        String message = error.equals(MemorySegment.NULL)
                                ? "czarlib failed with status " + status
                                : error.reinterpret(Long.MAX_VALUE).getString(0);
                        throw new ZarException(message);
                    }
                    return result.get(ValueLayout.JAVA_INT, 0) != 0;
                } finally {
                    if (!error.equals(MemorySegment.NULL))
                        FREE.invokeExact(error);
                }
            } finally {
                for (var secret : secrets)
                    secret.fill((byte) 0);
            }
        } catch (ZarException e) {
            throw e;
        } catch (Throwable e) {
            throw new ZarException("FFM commit removal failed", e);
        }
    }

    private static MemorySegment strictCString(Arena arena, String value) throws ZarException {
        if (value.indexOf('\0') >= 0 || !StandardCharsets.UTF_8.newEncoder().canEncode(value)) {
            throw new ZarException("string contains NUL or invalid Unicode");
        }
        return arena.allocateFrom(value);
    }

    private static MemorySegment passwordBytes(Arena arena, MemoryLayout layout, ValueLayout size,
            byte[] password, List<MemorySegment> secrets) {
        var buffer = arena.allocate(Math.max(password.length, 1));
        secrets.add(buffer);
        MemorySegment.copy(MemorySegment.ofArray(password), 0, buffer, 0, password.length);
        var result = arena.allocate(layout);
        result.set(ADDRESS, 0, buffer);
        if (size.byteSize() == Long.BYTES)
            result.set(ValueLayout.JAVA_LONG, ADDRESS.byteSize(), password.length);
        else
            result.set(ValueLayout.JAVA_INT, ADDRESS.byteSize(), password.length);
        return result;
    }

    /**
     * Executes the {@code encrypt_archive_commits} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String encryptArchiveCommits(String requestJson) throws ZarException {
        return executeJson("encrypt_archive_commits", requestJson);
    }

    /**
     * Executes the {@code change_encryption_for_commits} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String changeEncryptionForCommits(String requestJson) throws ZarException {
        return executeJson("change_encryption_for_commits", requestJson);
    }

    /**
     * Executes the {@code decrypt_archive_commits} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String decryptArchiveCommits(String requestJson) throws ZarException {
        return executeJson("decrypt_archive_commits", requestJson);
    }

    /**
     * Executes the {@code check_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String checkArchive(String requestJson) throws ZarException {
        return executeJson("check_archive", requestJson);
    }

    /**
     * Executes the {@code info_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String infoArchive(String requestJson) throws ZarException {
        return executeJson("info_archive", requestJson);
    }

    /**
     * Executes the {@code cross_commit_references} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String crossCommitReferences(String requestJson) throws ZarException {
        return executeJson("cross_commit_references", requestJson);
    }

    /**
     * Executes the {@code list_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String listArchive(String requestJson) throws ZarException {
        return executeJson("list_archive", requestJson);
    }

    /**
     * Executes the {@code diff_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String diffArchive(String requestJson) throws ZarException {
        return executeJson("diff_archive", requestJson);
    }

    /**
     * Executes the {@code update_commit_details} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String updateCommitDetails(String requestJson) throws ZarException {
        return executeJson("update_commit_details", requestJson);
    }

    /**
     * Executes the {@code grep_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String grepArchive(String requestJson) throws ZarException {
        return executeJson("grep_archive", requestJson);
    }

    /**
     * Executes the {@code extract_archive} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String extractArchive(String requestJson) throws ZarException {
        return executeJson("extract_archive", requestJson);
    }

    /**
     * Executes the {@code extract_archive_to_memory} operation.
     * 
     * @param requestJson the JSON request object
     * @return the operation's JSON response
     * @throws ZarException if the request or native operation fails
     */
    public static String extractArchiveToMemory(String requestJson) throws ZarException {
        return executeJson("extract_archive_to_memory", requestJson);
    }
}
