package org.zar.jarlib.ffm;

import static org.junit.jupiter.api.Assertions.*;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.EOFException;
import java.io.FilterInputStream;
import java.io.FilterOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;

final class RecoveryStreamTest {
    private static final ZarLibrary.StreamRecoveryOptions OPTIONS =
            new ZarLibrary.StreamRecoveryOptions(2, 0);

    private interface Closer { void close() throws IOException; }

    private static ZarLibrary.RecoveryConnection connection(InputStream input, OutputStream output, Closer close) {
        return new ZarLibrary.RecoveryConnection() {
            public InputStream input() { return input; }
            public OutputStream output() { return output; }
            public void close() throws IOException { close.close(); }
        };
    }

    private static ZarLibrary.RecoveryConnection receiverConnection(
            Socket socket, AtomicInteger closes) throws IOException {
        // This test deliberately resets the socket; generic SocketException is not retryable.
        InputStream input = new FilterInputStream(socket.getInputStream()) {
            @Override public int read(byte[] bytes, int offset, int length) throws IOException {
                try { return super.read(bytes, offset, length); }
                catch (SocketException error) {
                    throw new ZarLibrary.RecoveryException(
                            ZarLibrary.RecoveryErrorKind.CONNECTION_RESET, "simulated disconnect", error);
                }
            }
        };
        OutputStream output = new FilterOutputStream(socket.getOutputStream()) {
            @Override public void write(byte[] bytes, int offset, int length) throws IOException {
                try { out.write(bytes, offset, length); }
                catch (SocketException error) {
                    throw new ZarLibrary.RecoveryException(
                            ZarLibrary.RecoveryErrorKind.CONNECTION_RESET, "simulated disconnect", error);
                }
            }
        };
        return connection(input, output, () -> {
            closes.incrementAndGet();
            socket.close();
        });
    }

    @Test
    void lostAcknowledgementIsRetriedWithoutDuplicatingData() throws Exception {
        byte[] data = new byte[1_100_000];
        for (int i = 0; i < data.length; i++) data[i] = (byte)(i % 251);
        AtomicInteger senderConnections = new AtomicInteger(), receiverConnections = new AtomicInteger();
        AtomicInteger senderCloses = new AtomicInteger(), receiverCloses = new AtomicInteger();
        boolean[] sourceClosed = {false};
        InputStream source = new ByteArrayInputStream(data) {
            @Override public void close() { sourceClosed[0] = true; }
        };
        ByteArrayOutputStream destination = new ByteArrayOutputStream();
        try (ServerSocket listener = new ServerSocket(0, 10, InetAddress.getLoopbackAddress());
             var executor = Executors.newSingleThreadExecutor()) {
            listener.setSoTimeout(5000);
            var receiver = executor.submit(() -> {
                ZarLibrary.receiveRecoverableStream(destination, () -> {
                    Socket socket = listener.accept();
                    socket.setSoTimeout(5000);
                    receiverConnections.incrementAndGet();
                    return receiverConnection(socket, receiverCloses);
                }, OPTIONS);
                return null;
            });
            ZarLibrary.sendRecoverableStream(source, () -> {
                Socket socket = new Socket(InetAddress.getLoopbackAddress(), listener.getLocalPort());
                socket.setSoTimeout(5000);
                int number = senderConnections.incrementAndGet();
                if (number == 1) socket.setSoLinger(true, 0);
                InputStream input = new FilterInputStream(socket.getInputStream()) {
                    @Override public int read(byte[] bytes, int offset, int length) throws IOException {
                        System.gc();
                        int count = super.read(bytes, offset, Math.min(length, 5));
                        if (number == 1 && count > 0) throw new ZarLibrary.RecoveryException(
                                ZarLibrary.RecoveryErrorKind.CONNECTION_RESET, "lost acknowledgement");
                        return count;
                    }
                };
                return connection(input, socket.getOutputStream(), () -> {
                    senderCloses.incrementAndGet();
                    socket.close();
                });
            }, OPTIONS);
            receiver.get(10, TimeUnit.SECONDS);
        }
        assertArrayEquals(data, destination.toByteArray());
        assertEquals(2, senderConnections.get());
        assertEquals(2, receiverConnections.get());
        assertEquals(senderConnections.get(), senderCloses.get());
        assertEquals(receiverConnections.get(), receiverCloses.get());
        assertFalse(sourceClosed[0]);
    }

    @Test
    void retryClassificationAndCleanupFailures() {
        var retry = new ZarLibrary.RecoveryException(ZarLibrary.RecoveryErrorKind.CONNECTION_RESET, "reset");
        AtomicInteger calls = new AtomicInteger();
        IOException error = assertThrows(IOException.class, () ->
            ZarLibrary.sendRecoverableStream(new ByteArrayInputStream(new byte[0]), () -> {
                int number = calls.incrementAndGet();
                return connection(new InputStream() {
                    @Override public int read() throws IOException { throw retry; }
                }, new ByteArrayOutputStream(), () -> { throw new IOException("close " + number); });
            }, new ZarLibrary.StreamRecoveryOptions(1, 0)));
        assertSame(retry, error);
        assertEquals(2, calls.get());
        assertEquals(2, error.getSuppressed().length);
        assertEquals("close 1", error.getSuppressed()[0].getMessage());
        assertEquals("close 2", error.getSuppressed()[1].getMessage());

        calls.set(0);
        var timeout = new SocketTimeoutException("connect timed out");
        assertSame(timeout, assertThrows(SocketTimeoutException.class, () ->
            ZarLibrary.sendRecoverableStream(new ByteArrayInputStream(new byte[0]), () -> {
                calls.incrementAndGet();
                throw timeout;
            }, OPTIONS)));
        assertEquals(3, calls.get());
        calls.set(0);
        IOException fatal = new IOException("fatal connector");
        assertSame(fatal, assertThrows(IOException.class, () ->
            ZarLibrary.sendRecoverableStream(new ByteArrayInputStream(new byte[0]), () -> {
                calls.incrementAndGet();
                throw fatal;
            }, OPTIONS)));
        assertEquals(1, calls.get());
    }

    @Test
    void closesSuccessfulConnectionAndPreservesEndpointFailure() throws Exception {
        byte[] completion = ByteBuffer.allocate(36).order(ByteOrder.LITTLE_ENDIAN)
                .put("ZARREC01".getBytes()).putInt(0).put(new byte[16]).putLong(0).array();
        IOException close = new IOException("close failure");
        boolean[] destinationClosed = {false};
        OutputStream destination = new ByteArrayOutputStream() {
            @Override public void close() { destinationClosed[0] = true; }
        };
        IOException failure = assertThrows(IOException.class, () ->
            ZarLibrary.receiveRecoverableStream(destination, () ->
                connection(new ByteArrayInputStream(completion), new ByteArrayOutputStream(), () -> { throw close; }),
                OPTIONS));
        assertTrue(failure.getMessage().contains("cleanup"));
        assertSame(close, failure.getSuppressed()[0]);
        assertFalse(destinationClosed[0]);

        ByteArrayOutputStream encoded = new ByteArrayOutputStream();
        try (var writer = new ZarLibrary.CompressedStream(null, encoded, false,
                new ZarLibrary.StreamBlockId(new UUID(1, 2), 0), null)) {
            writer.write(new byte[] {1, 2, 3}, 0, 3);
            writer.flush();
        }
        byte[] block = encoded.toByteArray();
        byte[] wire = ByteBuffer.allocate(12 + block.length).order(ByteOrder.LITTLE_ENDIAN)
                .put("ZARREC01".getBytes()).putInt(block.length).put(block).array();
        IOException writeFailure = new IOException("destination failure");
        AtomicInteger calls = new AtomicInteger();
        IOException result = assertThrows(IOException.class, () ->
            ZarLibrary.receiveRecoverableStream(new OutputStream() {
                @Override public void write(int value) throws IOException { throw writeFailure; }
            }, () -> {
                calls.incrementAndGet();
                return connection(new ByteArrayInputStream(wire), new ByteArrayOutputStream(), () -> { throw close; });
            }, OPTIONS));
        assertSame(writeFailure, result);
        assertArrayEquals(new Throwable[] {close}, result.getSuppressed());
        assertEquals(1, calls.get());

        IOException sourceFailure = new EOFException("source failed");
        calls.set(0);
        assertSame(sourceFailure, assertThrows(IOException.class, () ->
            ZarLibrary.sendRecoverableStream(new InputStream() {
                @Override public int read() throws IOException { throw sourceFailure; }
            }, () -> { calls.incrementAndGet(); throw new IOException(); }, OPTIONS)));
        assertEquals(0, calls.get());
    }

    @Test
    void invalidConnectionsAreClosedAndOptionsValidated() {
        assertThrows(IllegalArgumentException.class, () -> new ZarLibrary.StreamRecoveryOptions(-1, 0));
        assertThrows(IllegalArgumentException.class, () -> new ZarLibrary.StreamRecoveryOptions(0, -1));
        AtomicInteger closed = new AtomicInteger();
        assertThrows(NullPointerException.class, () ->
            ZarLibrary.sendRecoverableStream(new ByteArrayInputStream(new byte[0]), () ->
                connection(null, new ByteArrayOutputStream(), () -> { closed.incrementAndGet(); }), OPTIONS));
        assertEquals(1, closed.get());
    }

    @Test
    void everyExplicitKindRetriesAndNativeFailuresDoNotUseStaleExceptions() {
        for (var kind : ZarLibrary.RecoveryErrorKind.values()) {
            var failure = new ZarLibrary.RecoveryException(kind, kind.name());
            AtomicInteger calls = new AtomicInteger();
            assertSame(failure, assertThrows(IOException.class, () ->
                ZarLibrary.sendRecoverableStream(new ByteArrayInputStream(new byte[0]), () -> {
                    calls.incrementAndGet();
                    throw failure;
                }, new ZarLibrary.StreamRecoveryOptions(1, 0))));
            assertEquals(2, calls.get(), kind.name());
        }

        AtomicInteger calls = new AtomicInteger(), closed = new AtomicInteger();
        ZarException error = assertThrows(ZarException.class, () ->
            ZarLibrary.receiveRecoverableStream(new ByteArrayOutputStream(), () -> {
                if (calls.incrementAndGet() == 1) throw new SocketTimeoutException("temporary");
                return connection(new ByteArrayInputStream(new byte[8]), new ByteArrayOutputStream(),
                        () -> { closed.incrementAndGet(); });
            }, OPTIONS));
        assertTrue(error.getMessage().contains("invalid recovery protocol"));
        assertEquals(2, calls.get());
        assertEquals(1, closed.get());
    }
}
