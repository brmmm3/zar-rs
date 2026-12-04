package org.zar.jarlib.ffm;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.foreign.AddressLayout;
import java.lang.foreign.Arena;
import java.lang.foreign.FunctionDescriptor;
import java.lang.foreign.Linker;
import java.lang.foreign.MemoryLayout;
import java.lang.foreign.MemorySegment;
import java.lang.foreign.ValueLayout;
import java.lang.invoke.MethodHandle;
import java.lang.ref.Cleaner;
import java.lang.ref.Reference;
import java.lang.ref.WeakReference;
import java.nio.ByteBuffer;
import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;

final class CompressedStreamSupport implements AutoCloseable {
    private static final Cleaner CLEANER = Cleaner.create();
    private static final ValueLayout SIZE = (ValueLayout) Linker.nativeLinker().canonicalLayouts().get("size_t");
    private static final AddressLayout ADDRESS = ValueLayout.ADDRESS;
    private static final MemoryLayout BLOCK_ID = MemoryLayout.structLayout(
            MemoryLayout.sequenceLayout(16, ValueLayout.JAVA_BYTE), ValueLayout.JAVA_INT);
    private static final MethodHandle NEW = ZarLibrary.downcall("czarlib_compressed_stream_new",
            FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS, ADDRESS, ValueLayout.JAVA_INT,
                    ADDRESS, ADDRESS, ADDRESS, ADDRESS));
    private static final MethodHandle READ = ZarLibrary.downcall("czarlib_compressed_stream_read",
            FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS, ADDRESS, SIZE, ADDRESS, ADDRESS));
    private static final MethodHandle WRITE = ZarLibrary.downcall("czarlib_compressed_stream_write",
            FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS, ADDRESS, SIZE, ADDRESS, ADDRESS));
    private static final MethodHandle FLUSH = ZarLibrary.downcall("czarlib_compressed_stream_flush",
            FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS, ADDRESS));
    private static final MethodHandle BLOCK = ZarLibrary.downcall("czarlib_compressed_stream_block_id",
            FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS, ValueLayout.JAVA_INT, ADDRESS, ADDRESS, ADDRESS));
    private static final MethodHandle FREE = ZarLibrary.downcall("czarlib_compressed_stream_free",
            FunctionDescriptor.ofVoid(ADDRESS));
    private static final int MAX_TRANSFER = 1024 * 1024;

    private final InputStream input;
    private final OutputStream output;
    private final State state;
    private final Cleaner.Cleanable cleanable;

    private static final class State implements Runnable {
        private final Arena arena;
        private final AtomicReference<Throwable> failure;
        private MemorySegment handle = MemorySegment.NULL;
        private boolean closed;
        private boolean busy;

        State(Arena arena, AtomicReference<Throwable> failure) {
            this.arena = arena;
            this.failure = failure;
        }

        void begin() throws IOException {
            if (closed) throw new IOException("compressed stream is closed");
            if (busy) throw new IOException("compressed stream callbacks cannot reenter the stream");
            failure.set(null);
            busy = true;
        }

        void end() {
            failure.set(null);
            busy = false;
        }

        void cleanup() throws Throwable {
            if (!closed) {
                if (!handle.equals(MemorySegment.NULL)) {
                    FREE.invokeExact(handle);
                    handle = MemorySegment.NULL;
                }
                arena.close();
                closed = true;
            }
        }

        @Override public synchronized void run() {
            try { cleanup(); }
            catch (Throwable failure) { throw new IllegalStateException("compressed stream cleanup failed", failure); }
        }
    }

    // Upcall stubs must not keep the wrapper alive through a transport callback.
    private static final class WeakInput extends InputStream {
        private final WeakReference<InputStream> input;
        WeakInput(InputStream input) { this.input = new WeakReference<>(input); }
        private InputStream target() throws IOException {
            InputStream target = input.get();
            if (target == null) throw new IOException("compressed input is no longer available");
            return target;
        }
        @Override public int read() throws IOException { return target().read(); }
        @Override public int read(byte[] b, int off, int len) throws IOException { return target().read(b, off, len); }
    }

    private static final class WeakOutput extends OutputStream {
        private final WeakReference<OutputStream> output;
        WeakOutput(OutputStream output) { this.output = new WeakReference<>(output); }
        private OutputStream target() throws IOException {
            OutputStream target = output.get();
            if (target == null) throw new IOException("compressed output is no longer available");
            return target;
        }
        @Override public void write(int b) throws IOException { target().write(b); }
        @Override public void write(byte[] b, int off, int len) throws IOException { target().write(b, off, len); }
        @Override public void flush() throws IOException { target().flush(); }
    }

    CompressedStreamSupport(InputStream input, OutputStream output, boolean legacy,
            ZarLibrary.StreamBlockId nextWrite, ZarLibrary.StreamBlockId nextRead) throws ZarException {
        if (input == null && output == null) throw new IllegalArgumentException("input or output is required");
        if (legacy && (nextWrite != null || nextRead != null))
            throw new IllegalArgumentException("legacy streams cannot resume with block IDs");
        this.input = input;
        this.output = output;
        Arena arena = Arena.ofShared();
        State created = null;
        try {
            AtomicReference<Throwable> failure = new AtomicReference<>();
            created = new State(arena, failure);
            var callbacks = new StreamSupport.Callbacks(null, input == null ? null : new WeakInput(input),
                    output == null ? null : new WeakOutput(output), failure);
            MemorySegment transport = StreamSupport.stream(arena, callbacks);
            MemorySegment flush = output == null ? MemorySegment.NULL
                    : StreamSupport.upcall(arena, callbacks, "flush",
                            FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS));
            try (Arena args = Arena.ofConfined()) {
                MemorySegment result = args.allocate(ADDRESS);
                MemorySegment error = args.allocate(ADDRESS);
                int status = (int) NEW.invokeExact(transport, flush, legacy ? 1 : 0,
                        encode(args, nextWrite), encode(args, nextRead), result, error);
                created.handle = result.get(ADDRESS, 0);
                StreamSupport.check(status, error, failure);
            }
            state = created;
            cleanable = CLEANER.register(this, state);
        } catch (Throwable failure) {
            try {
                if (created == null) arena.close();
                else created.cleanup();
            } catch (Throwable cleanup) { failure.addSuppressed(cleanup); }
            if (failure instanceof ZarException error) throw error;
            if (failure instanceof Error error) throw error;
            throw new ZarException("FFM compressed stream creation failed", failure);
        }
    }

    private static MemorySegment encode(Arena arena, ZarLibrary.StreamBlockId value) {
        if (value == null) return MemorySegment.NULL;
        MemorySegment id = arena.allocate(BLOCK_ID);
        byte[] bytes = ByteBuffer.allocate(16).putLong(value.streamId().getMostSignificantBits())
                .putLong(value.streamId().getLeastSignificantBits()).array();
        MemorySegment.copy(MemorySegment.ofArray(bytes), 0, id, 0, 16);
        id.set(ValueLayout.JAVA_INT, 16, (int) value.blockIndex());
        return id;
    }

    private static ZarLibrary.StreamBlockId decode(MemorySegment id) {
        byte[] bytes = id.asSlice(0, 16).toArray(ValueLayout.JAVA_BYTE);
        ByteBuffer data = ByteBuffer.wrap(bytes);
        return new ZarLibrary.StreamBlockId(new UUID(data.getLong(), data.getLong()),
                Integer.toUnsignedLong(id.get(ValueLayout.JAVA_INT, 16)));
    }

    private static int size(MemorySegment slot) {
        return SIZE.byteSize() == Long.BYTES
                ? Math.toIntExact(slot.get(ValueLayout.JAVA_LONG, 0))
                : Math.toIntExact(Integer.toUnsignedLong(slot.get(ValueLayout.JAVA_INT, 0)));
    }

    private static ZarException failure(Throwable failure) {
        if (failure instanceof ZarException error) return error;
        if (failure instanceof Error error) throw error;
        return new ZarException("FFM compressed stream call failed", failure);
    }

    int read(byte[] bytes, int offset, int length) throws IOException, ZarException {
        Objects.checkFromIndexSize(offset, length, bytes.length);
        synchronized (state) {
            state.begin();
            try (Arena args = Arena.ofConfined()) {
                if (input == null) throw new IOException("transport is not readable");
                int capacity = Math.min(length, MAX_TRANSFER);
                MemorySegment data = args.allocate(Math.max(1, capacity));
                MemorySegment count = args.allocate(SIZE), error = args.allocate(ADDRESS);
                int status = SIZE.byteSize() == Long.BYTES
                        ? (int) READ.invokeExact(state.handle, data, (long) capacity, count, error)
                        : (int) READ.invokeExact(state.handle, data, capacity, count, error);
                StreamSupport.check(status, error, state.failure);
                int n = size(count);
                if (n > 0) MemorySegment.copy(data, 0, MemorySegment.ofArray(bytes), offset, n);
                return n == 0 && length != 0 ? -1 : n;
            } catch (IOException e) { throw e; }
            catch (Throwable e) { throw failure(e); }
            finally { state.end(); Reference.reachabilityFence(this); }
        }
    }

    void write(byte[] bytes, int offset, int length) throws IOException, ZarException {
        Objects.checkFromIndexSize(offset, length, bytes.length);
        synchronized (state) {
            state.begin();
            try (Arena args = Arena.ofConfined()) {
                if (output == null) throw new IOException("transport is not writable");
                MemorySegment data = args.allocate(Math.max(1, Math.min(length, MAX_TRANSFER)));
                MemorySegment count = args.allocate(SIZE), error = args.allocate(ADDRESS);
                int total = 0;
                while (total < length) {
                    int amount = Math.min(length - total, MAX_TRANSFER);
                    MemorySegment.copy(MemorySegment.ofArray(bytes), offset + total, data, 0, amount);
                    int status = SIZE.byteSize() == Long.BYTES
                            ? (int) WRITE.invokeExact(state.handle, data, (long) amount, count, error)
                            : (int) WRITE.invokeExact(state.handle, data, amount, count, error);
                    StreamSupport.check(status, error, state.failure);
                    int n = size(count);
                    if (n <= 0) throw new IOException("compressed stream made no write progress");
                    total += n;
                }
            } catch (IOException e) { throw e; }
            catch (Throwable e) { throw failure(e); }
            finally { state.end(); Reference.reachabilityFence(this); }
        }
    }

    void flush() throws IOException, ZarException {
        synchronized (state) {
            state.begin();
            try (Arena args = Arena.ofConfined()) {
                MemorySegment error = args.allocate(ADDRESS);
                int status = (int) FLUSH.invokeExact(state.handle, error);
                StreamSupport.check(status, error, state.failure);
            } catch (Throwable e) { throw failure(e); }
            finally { state.end(); Reference.reachabilityFence(this); }
        }
    }

    ZarLibrary.StreamBlockId blockId(int which) throws IOException, ZarException {
        synchronized (state) {
            state.begin();
            try (Arena args = Arena.ofConfined()) {
                MemorySegment id = args.allocate(BLOCK_ID);
                MemorySegment present = args.allocate(ValueLayout.JAVA_INT), error = args.allocate(ADDRESS);
                int status = (int) BLOCK.invokeExact(state.handle, which, id, present, error);
                StreamSupport.check(status, error, state.failure);
                return present.get(ValueLayout.JAVA_INT, 0) == 0 ? null : decode(id);
            } catch (Throwable e) { throw failure(e); }
            finally { state.end(); Reference.reachabilityFence(this); }
        }
    }

    @Override public void close() throws IOException {
        synchronized (state) {
            if (state.busy) throw new IOException("compressed stream callbacks cannot reenter the stream");
            try {
                state.cleanup();
                cleanable.clean();
            }
            catch (Throwable e) {
                if (e instanceof Error error) throw error;
                throw new IOException("compressed stream cleanup failed", e);
            }
            finally { Reference.reachabilityFence(this); }
        }
    }
}
