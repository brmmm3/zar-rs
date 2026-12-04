using System.Net;
using System.Net.Sockets;
using Xunit;
using Zar;

namespace Zar.Tests;

public sealed partial class ZarLibTests
{
    private sealed class RecoverySocketStream(Socket socket, string fault, Action onDispose) : Stream
    {
        private readonly NetworkStream _inner = new(socket, ownsSocket: true)
        {
            ReadTimeout = 5000,
            WriteTimeout = 5000,
        };
        private string _fault = fault;
        private int _writes;
        private int _reads;
        private bool _disposed;

        public override bool CanRead => !_disposed;
        public override bool CanWrite => !_disposed;
        public override bool CanSeek => false;
        public override long Length => throw new NotSupportedException();
        public override long Position { get => throw new NotSupportedException(); set => throw new NotSupportedException(); }
        public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
        public override void SetLength(long value) => throw new NotSupportedException();

        private void Disconnect()
        {
            _fault = "";
            _inner.Dispose();
        }

        private static IOException Reset() =>
            new("injected reset", new SocketException((int)SocketError.ConnectionReset));

        public override int Read(byte[] buffer, int offset, int count)
        {
            if (++_reads == 2) GC.Collect();
            var read = _inner.Read(buffer, offset, Math.Min(count, 97));
            if (read > 0 && _fault == "lost_ack")
            {
                Disconnect();
                throw Reset();
            }
            return read;
        }

        public override void Write(byte[] buffer, int offset, int count)
        {
            _writes++;
            if (_fault == "partial" && _writes == 2)
            {
                _inner.Write(buffer, offset, Math.Min(count, 20));
                Disconnect();
                throw Reset();
            }
            _inner.Write(buffer, offset, count);
        }

        public override void Flush()
        {
            if (_fault == "flush")
            {
                Disconnect();
                throw Reset();
            }
            _inner.Flush();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing && !_disposed)
            {
                _disposed = true;
                _inner.Dispose();
                onDispose();
                if (_fault == "dispose") throw new IOException("dispose failure");
            }
            base.Dispose(disposing);
        }
    }

    [Theory]
    [InlineData("none")]
    [InlineData("empty")]
    [InlineData("connect")]
    [InlineData("partial")]
    [InlineData("lost_ack")]
    [InlineData("flush")]
    [InlineData("dispose")]
    public async Task RecoverableStreamRoundTripAndReconnect(string fault)
    {
        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        var endpoint = (IPEndPoint)listener.LocalEndpoint;
        var options = new ZarStreamRecoveryOptions { MaxReconnects = 3, ReconnectDelay = TimeSpan.Zero };
        var senderAttempts = 0;
        var receiverAttempts = 0;
        var senderDisposals = 0;
        var receiverDisposals = 0;
        Func<Stream> sender = () =>
        {
            var attempt = Interlocked.Increment(ref senderAttempts);
            if (fault == "connect" && attempt == 1) throw new SocketException((int)SocketError.ConnectionRefused);
            var socket = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
            try { socket.Connect(endpoint); }
            catch { socket.Dispose(); throw; }
            return new RecoverySocketStream(socket, attempt == 1 ? fault : "", () => Interlocked.Increment(ref senderDisposals));
        };
        Func<Stream> receiver = () =>
        {
            Interlocked.Increment(ref receiverAttempts);
            return new RecoverySocketStream(listener.AcceptSocket(), "", () => Interlocked.Increment(ref receiverDisposals));
        };
        var payload = fault == "empty" ? [] : Enumerable.Range(0, 1_060_000).Select(i => (byte)(i % 251)).ToArray();
        using var source = new MemoryStream(payload);
        using var destination = new MemoryStream();
        var receiving = Task.Run(() => ZarLibrary.ReceiveRecoverableStream(destination, receiver, options));
        try
        {
            if (fault == "dispose")
            {
                var error = Assert.Throws<AggregateException>(() => ZarLibrary.SendRecoverableStream(source, sender, options));
                Assert.Single(error.InnerExceptions);
                Assert.Contains("dispose failure", error.InnerExceptions[0].Message);
            }
            else
            {
                ZarLibrary.SendRecoverableStream(source, sender, options);
            }
            await receiving.WaitAsync(TimeSpan.FromSeconds(10));
            Assert.Equal(payload, destination.ToArray());
            var connections = fault is "partial" or "lost_ack" or "flush" ? 2 : 1;
            Assert.Equal(connections, senderDisposals);
            Assert.Equal(connections, receiverDisposals);
            Assert.Equal(connections, receiverAttempts);
            Assert.Equal(connections + (fault == "connect" ? 1 : 0), senderAttempts);
            Assert.True(source.CanRead);
            Assert.True(destination.CanWrite);
        }
        finally
        {
            listener.Stop();
        }
    }

    private sealed class RecoveryFailureStream(Exception writeFailure, Exception disposeFailure, Action onDispose) : Stream
    {
        public override bool CanRead => true;
        public override bool CanWrite => true;
        public override bool CanSeek => false;
        public override long Length => throw new NotSupportedException();
        public override long Position { get => throw new NotSupportedException(); set => throw new NotSupportedException(); }
        public override int Read(byte[] buffer, int offset, int count) => 0;
        public override void Write(byte[] buffer, int offset, int count) => throw writeFailure;
        public override void Flush() { }
        public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
        public override void SetLength(long value) => throw new NotSupportedException();
        protected override void Dispose(bool disposing)
        {
            if (disposing) { onDispose(); throw disposeFailure; }
            base.Dispose(disposing);
        }
    }

    [Fact]
    public void RecoverableStreamErrorsAndResourceCleanup()
    {
        using var source = new MemoryStream([1]);
        var retry = new ZarStreamRecoveryOptions { MaxReconnects = 2, ReconnectDelay = TimeSpan.Zero };
        var failure = new SocketException((int)SocketError.ConnectionRefused);
        var attempts = 0;
        Assert.Same(failure, Assert.Throws<SocketException>(() =>
            ZarLibrary.SendRecoverableStream(source, () => { attempts++; throw failure; }, retry)));
        Assert.Equal(3, attempts);

        source.Position = 0;
        var fatal = new IOException("non-retryable");
        attempts = 0;
        Assert.Same(fatal, Assert.Throws<IOException>(() =>
            ZarLibrary.SendRecoverableStream(source, () => { attempts++; throw fatal; }, retry)));
        Assert.Equal(1, attempts);

        source.Position = 0;
        var reset = new IOException("reset", new SocketException((int)SocketError.ConnectionReset));
        var cleanup = new IOException("dispose failure");
        var disposals = 0;
        var aggregate = Assert.Throws<AggregateException>(() =>
            ZarLibrary.SendRecoverableStream(source,
                () => new RecoveryFailureStream(reset, cleanup, () => disposals++), retry));
        Assert.Equal(3, disposals);
        Assert.Same(reset, aggregate.InnerExceptions[0]);
        Assert.Equal(3, aggregate.InnerExceptions.Count(e => ReferenceEquals(e, cleanup)));

        var sourceFailure = new IOException("source failure");
        using var badSource = new FailingReader(sourceFailure);
        Assert.Same(sourceFailure, Assert.Throws<IOException>(() =>
            ZarLibrary.SendRecoverableStream(badSource, () => throw new InvalidOperationException("unexpected"))));
        using var output = new MemoryStream();
        Assert.Throws<InvalidOperationException>(() => ZarLibrary.ReceiveRecoverableStream(output, () => null!, retry));
        var readOnly = new MemoryStream([], writable: false);
        Assert.Throws<ArgumentException>(() => ZarLibrary.ReceiveRecoverableStream(output, () => readOnly, retry));
        Assert.False(readOnly.CanRead);
        Assert.Throws<ArgumentNullException>(() => ZarLibrary.SendRecoverableStream(source, null!, retry));
        Assert.Throws<ArgumentOutOfRangeException>(() => ZarLibrary.SendRecoverableStream(source, () => source,
            new ZarStreamRecoveryOptions { MaxReconnects = -1 }));
        Assert.Throws<ArgumentOutOfRangeException>(() => ZarLibrary.SendRecoverableStream(source, () => source,
            new ZarStreamRecoveryOptions { ReconnectDelay = TimeSpan.FromTicks(1) }));
    }

    [Fact]
    public async Task RecoverableStreamPreservesDestinationFailure()
    {
        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        var endpoint = (IPEndPoint)listener.LocalEndpoint;
        var disposals = 0;
        var options = new ZarStreamRecoveryOptions { MaxReconnects = 0, ReconnectDelay = TimeSpan.Zero };
        var failure = new IOException("destination failure");
        using var source = new MemoryStream(new byte[100]);
        using var destination = new FailingWriter(failure);
        var sending = Task.Run(() => ZarLibrary.SendRecoverableStream(source, () =>
        {
            var socket = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
            try { socket.Connect(endpoint); }
            catch { socket.Dispose(); throw; }
            return new RecoverySocketStream(socket, "", () => Interlocked.Increment(ref disposals));
        }, options));
        try
        {
            Assert.Same(failure, Assert.Throws<IOException>(() =>
                ZarLibrary.ReceiveRecoverableStream(destination,
                    () => new RecoverySocketStream(listener.AcceptSocket(), "", () => Interlocked.Increment(ref disposals)),
                    options)));
            await Assert.ThrowsAnyAsync<Exception>(async () => await sending.WaitAsync(TimeSpan.FromSeconds(10)));
            Assert.Equal(3, destination.Length);
            Assert.Equal(2, disposals);
        }
        finally { listener.Stop(); }
    }
}
