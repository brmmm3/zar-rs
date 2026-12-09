package org.zar.jarlib.ffm;

import java.lang.foreign.Arena;
import java.lang.foreign.AddressLayout;
import java.lang.foreign.FunctionDescriptor;
import java.lang.foreign.Linker;
import java.lang.foreign.MemoryLayout;
import java.lang.foreign.MemorySegment;
import java.lang.foreign.ValueLayout;
import java.lang.invoke.MethodHandle;
import java.lang.invoke.MethodHandles;
import java.lang.invoke.MethodType;
import java.util.Objects;
import java.util.concurrent.atomic.AtomicReference;

final class ControlSupport {
    private static final Linker LINKER = Linker.nativeLinker();
    private static final AddressLayout ADDRESS = ValueLayout.ADDRESS;
    private static final MemoryLayout CALLBACKS = MemoryLayout.structLayout(
            ADDRESS, ADDRESS, ADDRESS, ADDRESS);
    private static final MethodHandle EXECUTE = ZarLibrary.downcall("czarlib_execute_json_with_callbacks",
            FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS, ADDRESS, ADDRESS, ADDRESS, ADDRESS));

    private ControlSupport() {}

    static String execute(String operation, String request, ZarLibrary.ArchiveCallbacks callbacks)
            throws ZarException {
        Objects.requireNonNull(operation, "operation");
        Objects.requireNonNull(request, "request");
        Objects.requireNonNull(callbacks, "callbacks");
        if (operation.isEmpty() || operation.indexOf('\0') >= 0 || request.indexOf('\0') >= 0)
            throw new ZarException("operation and request must be non-empty C-compatible strings");
        try (Arena arena = Arena.ofShared()) {
            var state = new Callbacks(callbacks);
            MemorySegment nativeCallbacks = nativeCallbacks(arena, state);
            MemorySegment responseSlot = arena.allocate(ADDRESS);
            MemorySegment errorSlot = arena.allocate(ADDRESS);
            int status = (int) EXECUTE.invokeExact(arena.allocateFrom(operation),
                    arena.allocateFrom(request), nativeCallbacks, responseSlot, errorSlot);
            MemorySegment response = responseSlot.get(ADDRESS, 0);
            MemorySegment error = errorSlot.get(ADDRESS, 0);
            try {
                String message = error.equals(MemorySegment.NULL)
                        ? "czarlib operation failed (status " + status + ")"
                        : error.reinterpret(Long.MAX_VALUE).getString(0);
                if (state.failure.get() != null) throw new ZarException(message, state.failure.get());
                if (status != 0) throw new ZarException(message);
                if (response.equals(MemorySegment.NULL)) throw new ZarException("czarlib returned no response");
                return response.reinterpret(Long.MAX_VALUE).getString(0);
            } finally {
                if (!response.equals(MemorySegment.NULL)) ZarLibrary.freeString(response);
                if (!error.equals(MemorySegment.NULL)) ZarLibrary.freeString(error);
            }
        } catch (ZarException e) {
            throw e;
        } catch (Throwable e) {
            throw new ZarException("FFM callback operation failed", e);
        }
    }

    static MemorySegment nativeCallbacks(Arena arena, Callbacks state) throws ReflectiveOperationException {
        ZarLibrary.ArchiveCallbacks callbacks = state.callbacks;
        MemorySegment nativeCallbacks = arena.allocate(CALLBACKS);
        if (callbacks.onProgress() != null) {
            nativeCallbacks.set(ADDRESS, ADDRESS.byteSize(), upcall(arena, state, "event",
                FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS, ValueLayout.JAVA_INT,
                    ADDRESS, ValueLayout.JAVA_LONG),
                MethodType.methodType(int.class, MemorySegment.class, int.class,
                    MemorySegment.class, long.class)));
        }
        if (callbacks.isCancelled() != null) {
            nativeCallbacks.set(ADDRESS, 2 * ADDRESS.byteSize(), upcall(arena, state, "cancelled",
                FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS),
                MethodType.methodType(int.class, MemorySegment.class)));
        }
        if (callbacks.confirmOverwrite() != null) {
            nativeCallbacks.set(ADDRESS, 3 * ADDRESS.byteSize(), upcall(arena, state, "confirm",
                FunctionDescriptor.of(ValueLayout.JAVA_INT, ADDRESS, ADDRESS),
                MethodType.methodType(int.class, MemorySegment.class, MemorySegment.class)));
        }
        return nativeCallbacks;
    }

    private static MemorySegment upcall(Arena arena, Callbacks callbacks, String name,
            FunctionDescriptor descriptor, MethodType type) throws ReflectiveOperationException {
        MethodHandle method = MethodHandles.lookup().findVirtual(Callbacks.class, name, type).bindTo(callbacks);
        return LINKER.upcallStub(method, descriptor, arena);
    }

    static final class Callbacks {
        private final ZarLibrary.ArchiveCallbacks callbacks;
        final AtomicReference<Throwable> failure;

        Callbacks(ZarLibrary.ArchiveCallbacks callbacks) { this(callbacks, new AtomicReference<>()); }
        Callbacks(ZarLibrary.ArchiveCallbacks callbacks, AtomicReference<Throwable> failure) {
            this.callbacks = callbacks;
            this.failure = failure;
        }

        private int event(MemorySegment context, int kind, MemorySegment message, long value) {
            if (failure.get() != null) return 1;
            try {
                callbacks.onProgress().onProgress(ZarLibrary.ProgressEvent.values()[kind],
                        message.reinterpret(Long.MAX_VALUE).getString(0), value);
                return 0;
            } catch (Throwable e) {
                failure.compareAndSet(null, e);
                return 1;
            }
        }

        private int cancelled(MemorySegment context) {
            if (failure.get() != null) return -1;
            try {
                return callbacks.isCancelled().isCancelled() ? 1 : 0;
            } catch (Throwable e) {
                failure.compareAndSet(null, e);
                return -1;
            }
        }

        private int confirm(MemorySegment context, MemorySegment prompt) {
            if (failure.get() != null) return -1;
            try {
                return Objects.requireNonNull(callbacks.confirmOverwrite().confirm(
                        prompt.reinterpret(Long.MAX_VALUE).getString(0)), "overwrite decision").ordinal();
            } catch (Throwable e) {
                failure.compareAndSet(null, e);
                return -1;
            }
        }
    }
}
