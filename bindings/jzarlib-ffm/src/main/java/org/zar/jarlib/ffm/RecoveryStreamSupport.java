package org.zar.jarlib.ffm;

import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.foreign.AddressLayout;
import java.lang.foreign.Arena;
import java.lang.foreign.FunctionDescriptor;
import java.lang.foreign.Linker;
import java.lang.foreign.MemorySegment;
import java.lang.foreign.ValueLayout;
import java.lang.invoke.MethodHandle;
import java.lang.invoke.MethodHandles;
import java.lang.invoke.MethodType;
import java.net.SocketTimeoutException;
import java.util.ArrayList;
import java.util.List;
import java.util.Objects;
import java.util.concurrent.atomic.AtomicReference;

final class RecoveryStreamSupport {
    private static final Linker LINKER = Linker.nativeLinker();
    private static final ValueLayout SIZE = (ValueLayout) LINKER.canonicalLayouts().get("size_t");
    private static final AddressLayout ADDRESS = ValueLayout.ADDRESS;
    private static final FunctionDescriptor TRANSFER = FunctionDescriptor.of(ValueLayout.JAVA_INT,
            ADDRESS, ADDRESS, ADDRESS, SIZE, ValueLayout.JAVA_LONG, ADDRESS);
    private static final FunctionDescriptor CONNECT = FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS, ADDRESS);
    private static final FunctionDescriptor IO = FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS, ADDRESS, SIZE, ADDRESS);
    private static final FunctionDescriptor FLUSH = FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS);
    private static final FunctionDescriptor RELEASE = FunctionDescriptor.ofVoid(ADDRESS);
    private static final MethodHandle SEND = ZarLibrary.downcall("czarlib_send_recoverable_stream", TRANSFER);
    private static final MethodHandle RECEIVE = ZarLibrary.downcall("czarlib_receive_recoverable_stream", TRANSFER);

    private final ZarLibrary.RecoveryConnector connector;
    private final AtomicReference<Throwable> callbackFailure = new AtomicReference<>();
    private final List<Throwable> cleanupFailures = new ArrayList<>();
    private ZarLibrary.RecoveryConnection connection;
    private StreamSupport.Callbacks callbacks;
    private MemorySegment readStub, writeStub, flushStub, releaseStub;
    private Throwable lastFailure;
    private Throwable cleanupRecordingFailure;

    private RecoveryStreamSupport(ZarLibrary.RecoveryConnector connector) {
        this.connector = connector;
    }

    private static long unsigned(int value) {
        return Integer.toUnsignedLong(value);
    }

    private MemorySegment stub(Arena arena, String name, MethodType type,
            FunctionDescriptor descriptor, boolean sized) throws Throwable {
        MethodHandle handle = MethodHandles.lookup().findVirtual(RecoveryStreamSupport.class, name, type).bindTo(this);
        if (sized && SIZE.byteSize() == Integer.BYTES) {
            MethodHandle unsigned = MethodHandles.lookup().findStatic(RecoveryStreamSupport.class, "unsigned",
                    MethodType.methodType(long.class, int.class));
            handle = MethodHandles.filterArguments(handle, 2, unsigned);
        }
        return LINKER.upcallStub(handle, descriptor, arena);
    }

    private int failed(Throwable failure) {
        lastFailure = failure;
        if (failure instanceof ZarLibrary.RecoveryException recovery) return switch (recovery.kind()) {
            case UNEXPECTED_EOF -> 2;
            case BROKEN_PIPE -> 3;
            case CONNECTION_ABORTED -> 4;
            case CONNECTION_RESET -> 5;
            case CONNECTION_REFUSED -> 6;
            case NOT_CONNECTED -> 7;
            case TIMED_OUT -> 8;
            case WOULD_BLOCK -> 9;
        };
        if (failure instanceof EOFException) return 2;
        if (failure instanceof SocketTimeoutException) return 8;
        return 1;
    }

    private void closeConnection(ZarLibrary.RecoveryConnection value) {
        try {
            value.close();
        } catch (Throwable failure) {
            try { cleanupFailures.add(failure); }
            catch (Throwable recordingFailure) { cleanupRecordingFailure = recordingFailure; }
        }
    }

    private int connect(MemorySegment context, MemorySegment result) {
        ZarLibrary.RecoveryConnection next = null;
        try {
            next = Objects.requireNonNull(connector.connect(), "connector returned null");
            var input = Objects.requireNonNull(next.input(), "connection input");
            var output = Objects.requireNonNull(next.output(), "connection output");
            var transport = new StreamSupport.Callbacks(null, input, output, callbackFailure);
            MemorySegment target = result.reinterpret(6 * ADDRESS.byteSize());
            target.set(ADDRESS, ADDRESS.byteSize(), readStub);
            target.set(ADDRESS, 2 * ADDRESS.byteSize(), writeStub);
            target.set(ADDRESS, 4 * ADDRESS.byteSize(), flushStub);
            target.set(ADDRESS, 5 * ADDRESS.byteSize(), releaseStub);
            callbacks = transport;
            connection = next;
            lastFailure = null;
            return 0;
        } catch (Throwable failure) {
            if (next != null) closeConnection(next);
            return failed(failure);
        }
    }

    private int read(MemorySegment context, MemorySegment data, long length, MemorySegment count) {
        try {
            if (callbacks.read(context, data, length, count) == 0) return 0;
            return failed(callbackFailure.getAndSet(null));
        } catch (Throwable failure) {
            return failed(failure);
        }
    }

    private int write(MemorySegment context, MemorySegment data, long length, MemorySegment count) {
        try {
            if (callbacks.write(context, data, length, count) == 0) return 0;
            return failed(callbackFailure.getAndSet(null));
        } catch (Throwable failure) {
            return failed(failure);
        }
    }

    private int flush(MemorySegment context) {
        try {
            if (callbacks.flush(context) == 0) return 0;
            return failed(callbackFailure.getAndSet(null));
        } catch (Throwable failure) {
            return failed(failure);
        }
    }

    private void release(MemorySegment context) {
        ZarLibrary.RecoveryConnection current = connection;
        connection = null;
        callbacks = null;
        closeConnection(current);
    }

    private void finish(Throwable failure) throws IOException, ZarException {
        if (!cleanupFailures.isEmpty() || cleanupRecordingFailure != null) {
            if (failure == null) failure = new IOException("recovery connection cleanup failed");
            for (Throwable cleanup : cleanupFailures) {
                if (cleanup == failure)
                    failure.addSuppressed(new IOException("recovery connection cleanup failed", cleanup));
                else
                    failure.addSuppressed(cleanup);
            }
            if (cleanupRecordingFailure != null) failure.addSuppressed(cleanupRecordingFailure);
        }
        if (failure instanceof IOException error) throw error;
        if (failure instanceof ZarException error) throw error;
        if (failure instanceof RuntimeException error) throw error;
        if (failure instanceof Error error) throw error;
        if (failure != null) throw new ZarException("FFM recovery call failed", failure);
    }

    static void transfer(InputStream input, OutputStream output, ZarLibrary.RecoveryConnector connector,
            ZarLibrary.StreamRecoveryOptions options) throws IOException, ZarException {
        Objects.requireNonNull(connector, "connector");
        Objects.requireNonNull(options, "options");
        var state = new RecoveryStreamSupport(connector);
        var endpointFailure = new AtomicReference<Throwable>();
        Throwable failure = null;
        try (Arena arena = Arena.ofShared()) {
            MemorySegment endpoint = StreamSupport.stream(arena,
                    new StreamSupport.Callbacks(null, input, output, endpointFailure));
            MethodType ioType = MethodType.methodType(int.class, MemorySegment.class,
                    MemorySegment.class, long.class, MemorySegment.class);
            state.readStub = state.stub(arena, "read", ioType, IO, true);
            state.writeStub = state.stub(arena, "write", ioType, IO, true);
            state.flushStub = state.stub(arena, "flush",
                    MethodType.methodType(int.class, MemorySegment.class), FLUSH, false);
            state.releaseStub = state.stub(arena, "release",
                    MethodType.methodType(void.class, MemorySegment.class), RELEASE, false);
            MemorySegment connectStub = state.stub(arena, "connect",
                    MethodType.methodType(int.class, MemorySegment.class, MemorySegment.class), CONNECT, false);
            MemorySegment errorSlot = arena.allocate(ADDRESS);
            MethodHandle operation = input != null ? SEND : RECEIVE;
            int status = SIZE.byteSize() == Long.BYTES
                    ? (int) operation.invokeExact(endpoint, MemorySegment.NULL, connectStub,
                            (long) options.maxReconnects(), options.reconnectDelayMillis(), errorSlot)
                    : (int) operation.invokeExact(endpoint, MemorySegment.NULL, connectStub,
                            options.maxReconnects(), options.reconnectDelayMillis(), errorSlot);
            MemorySegment error = errorSlot.get(ADDRESS, 0);
            try {
                failure = endpointFailure.get();
                if (failure == null && status != 0) {
                    if (state.lastFailure != null) failure = state.lastFailure;
                    else failure = new ZarException(error.equals(MemorySegment.NULL)
                            ? "czarlib recovery failed (status " + status + ")"
                            : error.reinterpret(Long.MAX_VALUE).getString(0));
                }
            } finally {
                if (!error.equals(MemorySegment.NULL)) ZarLibrary.freeString(error);
            }
        } catch (Throwable error) {
            if (failure == null) failure = error;
            else failure.addSuppressed(error);
        }
        state.finish(failure);
    }
}
