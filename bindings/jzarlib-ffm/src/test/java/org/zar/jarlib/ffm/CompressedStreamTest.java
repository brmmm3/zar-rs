package org.zar.jarlib.ffm;

import static org.junit.jupiter.api.Assertions.*;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.UUID;
import org.junit.jupiter.api.Test;

final class CompressedStreamTest {
    @Test
    void roundTripAndResume() throws Exception {
        ByteArrayOutputStream wire = new ByteArrayOutputStream();
        ZarLibrary.StreamBlockId first, next;
        int boundary;
        try (var writer = new ZarLibrary.CompressedStream(null, wire)) {
            assertNull(writer.lastWrittenBlock());
            writer.write("first".getBytes(), 0, 5);
            writer.flush();
            first = writer.lastWrittenBlock();
            next = writer.nextWriteBlock();
            assertNotNull(first);
            assertNotNull(next);
            assertEquals(0, first.blockIndex());
            assertEquals(1, next.blockIndex());
            assertEquals(first.streamId(), next.streamId());
            boundary = wire.size();
        }
        try (var writer = new ZarLibrary.CompressedStream(null, wire, false, next, null)) {
            writer.outputStream().write("second".getBytes());
            writer.flush();
        }
        byte[] all = wire.toByteArray();
        try (var reader = new ZarLibrary.CompressedStream(new ByteArrayInputStream(all, 0, boundary), null)) {
            byte[] result = new byte[5];
            assertEquals(2, reader.read(result, 0, 2));
            assertNull(reader.lastReadBlock());
            assertEquals(3, reader.read(result, 2, 3));
            assertEquals("first", new String(result));
            assertEquals(first, reader.lastReadBlock());
            assertEquals(-1, reader.read(result, 0, 1));
            assertEquals(0, reader.read(result, 0, 0));
        }
        try (var reader = new ZarLibrary.CompressedStream(
                new ByteArrayInputStream(all, boundary, all.length - boundary), null, false, null, next)) {
            assertArrayEquals("second".getBytes(), reader.inputStream().readAllBytes());
            assertEquals(next, reader.lastReadBlock());
        }
    }

    @Test
    void legacyLargeWritesAndExplicitBlockId() throws Exception {
        byte[] data = new byte[2_100_000];
        for (int i = 0; i < data.length; i++) data[i] = (byte)(i % 251);
        ByteArrayOutputStream wire = new ByteArrayOutputStream();
        try (var writer = new ZarLibrary.CompressedStream(null, wire, true, null, null)) {
            writer.write(data, 0, data.length);
            writer.flush();
            assertNull(writer.lastWrittenBlock());
            assertNull(writer.nextWriteBlock());
        }
        InputStream shortInput = new ByteArrayInputStream(wire.toByteArray()) {
            @Override public synchronized int read(byte[] b, int off, int len) {
                System.gc();
                return super.read(b, off, Math.min(len, 257));
            }
        };
        try (var reader = new ZarLibrary.CompressedStream(shortInput, null, true, null, null)) {
            assertArrayEquals(data, reader.inputStream().readAllBytes());
            assertNull(reader.lastReadBlock());
        }
        var id = new ZarLibrary.StreamBlockId(UUID.fromString("00112233-4455-6677-8899-aabbccddeeff"), 19);
        wire.reset();
        try (var writer = new ZarLibrary.CompressedStream(null, wire, false, id, null)) {
            writer.write(new byte[] {42}, 0, 1);
            writer.flush();
            assertEquals(id, writer.lastWrittenBlock());
        }
        try (var reader = new ZarLibrary.CompressedStream(new ByteArrayInputStream(wire.toByteArray()),
                null, false, null, id)) {
            assertEquals(42, reader.inputStream().read());
            assertEquals(id, reader.lastReadBlock());
        }
        assertThrows(IllegalArgumentException.class, () -> new ZarLibrary.StreamBlockId(UUID.randomUUID(), -1));
        assertThrows(IllegalArgumentException.class, () -> new ZarLibrary.CompressedStream(null, wire, true, id, null));
    }

    @Test
    void failuresCloseAndReentrancy() throws Exception {
        IOException failure = new IOException("flush failure");
        OutputStream output = new ByteArrayOutputStream() {
            @Override public void flush() throws IOException { throw failure; }
        };
        var writer = new ZarLibrary.CompressedStream(null, output);
        writer.write(new byte[] {1}, 0, 1);
        assertSame(failure, assertThrows(ZarException.class, writer::flush).getCause());
        assertTrue(assertThrows(ZarException.class, writer::flush).getMessage().contains("resume on a new stream"));
        writer.close();
        writer.close();
        assertThrows(IOException.class, () -> writer.write(new byte[0], 0, 0));

        boolean[] closed = {false};
        ByteArrayOutputStream unflushed = new ByteArrayOutputStream() {
            @Override public void close() { closed[0] = true; }
        };
        try (var unused = new ZarLibrary.CompressedStream(null, unflushed)) {
            unused.write(new byte[] {1}, 0, 1);
        }
        assertEquals(0, unflushed.size());
        assertFalse(closed[0]);
        ZarLibrary.CompressedStream[] reference = new ZarLibrary.CompressedStream[1];
        OutputStream reentrant = new ByteArrayOutputStream() {
            @Override public void flush() throws IOException { reference[0].close(); }
        };
        try (var stream = new ZarLibrary.CompressedStream(null, reentrant)) {
            reference[0] = stream;
            Throwable cause = assertThrows(ZarException.class, stream::flush).getCause();
            assertInstanceOf(IOException.class, cause);
            assertTrue(cause.getMessage().contains("reenter"));
        }
        IOException readFailure = new IOException("read failure");
        InputStream broken = new InputStream() {
            @Override public int read() throws IOException { throw readFailure; }
        };
        try (var reader = new ZarLibrary.CompressedStream(broken, null)) {
            assertSame(readFailure, assertThrows(ZarException.class,
                    () -> reader.read(new byte[1], 0, 1)).getCause());
        }
        try (var reader = new ZarLibrary.CompressedStream(new ByteArrayInputStream(new byte[] {1, 2}), null)) {
            assertThrows(ZarException.class, () -> reader.read(new byte[10], 0, 10));
        }
        try (var reader = new ZarLibrary.CompressedStream(new ByteArrayInputStream(new byte[] {1, 2}), null)) {
            assertInstanceOf(ZarException.class, assertThrows(IOException.class,
                    () -> reader.inputStream().read()).getCause());
        }
        IOException writeFailure = new IOException("write failure");
        OutputStream failingOutput = new OutputStream() {
            @Override public void write(int value) throws IOException { throw writeFailure; }
        };
        try (var stream = new ZarLibrary.CompressedStream(null, failingOutput)) {
            stream.write(new byte[] {1}, 0, 1);
            assertSame(writeFailure, assertThrows(ZarException.class, stream::flush).getCause());
            assertNull(stream.lastWrittenBlock());
            assertTrue(assertThrows(ZarException.class, stream::flush).getMessage().contains("resume on a new stream"));
        }
        assertThrows(IllegalArgumentException.class, () -> new ZarLibrary.CompressedStream(null, null));
    }

    @Test
    void serializesConcurrentWrites() throws Exception {
        ByteArrayOutputStream wire = new ByteArrayOutputStream();
        try (var writer = new ZarLibrary.CompressedStream(null, wire);
             var pool = Executors.newFixedThreadPool(4)) {
            var tasks = new ArrayList<Future<?>>();
            for (int i = 0; i < 4; i++) {
                tasks.add(pool.submit(() -> {
                    for (int j = 0; j < 50; j++) writer.write(new byte[] {1, 2, 3}, 0, 3);
                    return null;
                }));
            }
            for (var task : tasks) task.get();
            writer.flush();
        }
        try (var reader = new ZarLibrary.CompressedStream(new ByteArrayInputStream(wire.toByteArray()), null)) {
            byte[] expected = new byte[600];
            for (int i = 0; i < expected.length; i++) expected[i] = (byte)(i % 3 + 1);
            assertArrayEquals(expected, reader.inputStream().readAllBytes());
        }
    }
}
