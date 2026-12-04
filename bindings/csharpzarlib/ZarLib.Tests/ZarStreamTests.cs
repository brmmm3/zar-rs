using System.Text;
using Xunit;
using Zar;

namespace Zar.Tests;

public sealed partial class ZarLibTests
{
    private sealed class ShortReader(byte[] bytes) : MemoryStream(bytes)
    {
        private int _reads;
        public override int Read(byte[] buffer, int offset, int count)
        {
            if (++_reads == 2) GC.Collect();
            return base.Read(buffer, offset, Math.Min(count, 257));
        }
    }

    private sealed class NonSeekableWriter : Stream
    {
        public readonly MemoryStream Contents = new();
        public override bool CanRead => false;
        public override bool CanSeek => false;
        public override bool CanWrite => true;
        public override long Length => throw new NotSupportedException();
        public override long Position { get => throw new NotSupportedException(); set => throw new NotSupportedException(); }
        public override void Flush() => Contents.Flush();
        public override int Read(byte[] buffer, int offset, int count) => throw new NotSupportedException();
        public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
        public override void SetLength(long value) => throw new NotSupportedException();
        public override void Write(byte[] buffer, int offset, int count) => Contents.Write(buffer, offset, count);
    }

    private sealed class FailingReader(Exception failure) : MemoryStream(new byte[8])
    {
        public override int Read(byte[] buffer, int offset, int count) => throw failure;
    }

    private sealed class FailingWriter(Exception failure) : MemoryStream
    {
        public override void Write(byte[] buffer, int offset, int count)
        {
            base.Write(buffer, offset, Math.Min(3, count));
            throw failure;
        }
    }

    private sealed class FailingSeek(Exception failure) : MemoryStream
    {
        public override long Seek(long offset, SeekOrigin origin) => throw failure;
    }

    private sealed class FailingFlush(Exception failure) : MemoryStream
    {
        public override void Flush() => throw failure;
    }

    private sealed class ReentrantFlush : MemoryStream
    {
        public Action? OnFlush { get; set; }
        public override void Flush() => OnFlush?.Invoke();
    }

    [Fact]
    public void StreamingRoundTripWithShortReadsAndUnicodePaths()
    {
        var binary = Enumerable.Range(0, 180000).Select(i => (byte)(i * 37)).ToArray();
        using var source = new ShortReader(binary);
        using var empty = new MemoryStream();
        using var archive = new MemoryStream();
        ZarLibrary.CreateArchiveFromReaders(archive,
        [
            new("資料/é.bin", source),
            new("empty", empty),
        ], new { encoding_options = new { block_size = 65536, compression_level = 1 } });
        Assert.True(source.CanRead);
        using var destination = new NonSeekableWriter();
        archive.Position = 0;
        Assert.Equal((ulong)binary.Length, ZarLibrary.ExtractSingleFileToWriter(archive, "資料/é.bin", destination));
        Assert.Equal(binary, destination.Contents.ToArray());
        using var emptyDestination = new MemoryStream();
        archive.Position = 0;
        Assert.Equal(0UL, ZarLibrary.ExtractSingleFileToWriter(archive, "empty", emptyDestination));
        Assert.Empty(emptyDestination.ToArray());
        Assert.True(archive.CanRead);
    }

    [Fact]
    public void StreamingEncryptionAndNativeErrors()
    {
        using var source = new MemoryStream(Encoding.UTF8.GetBytes("secret text"));
        using var archive = new MemoryStream();
        ZarLibrary.CreateArchiveFromReaders(archive, [new("secret", source)],
            new { password = "secret", aead = "chacha20-poly1305", encryption_scope = "data" });
        using var destination = new MemoryStream();
        archive.Position = 0;
        Assert.Throws<ZarException>(() => ZarLibrary.ExtractSingleFileToWriter(archive, "secret", destination,
            new { password = "wrong" }));
        archive.Position = 0;
        Assert.Equal(11UL, ZarLibrary.ExtractSingleFileToWriter(archive, "secret", destination,
            new { password = "secret" }));
        Assert.Equal("secret text", Encoding.UTF8.GetString(destination.ToArray()));
        archive.Position = 0;
        Assert.Throws<ZarException>(() => ZarLibrary.ExtractSingleFileToWriter(archive, "missing", destination,
            new { password = "secret" }));
    }

    [Fact]
    public void StreamingPropagatesOriginalStreamFailuresAndKeepsPartialOutput()
    {
        var readFailure = new IOException("source failure");
        using var archive = new MemoryStream();
        using var source = new FailingReader(readFailure);
        Assert.Same(readFailure, Assert.Throws<IOException>(() =>
            ZarLibrary.CreateArchiveFromReaders(archive, [new("file", source)])));
        Assert.True(archive.Length > 0);

        var seekFailure = new IOException("seek failure");
        using var brokenArchive = new FailingSeek(seekFailure);
        Assert.Same(seekFailure, Assert.Throws<IOException>(() =>
            ZarLibrary.CreateArchiveFromReaders(brokenArchive, Array.Empty<ZarStreamInput>())));

        using var goodArchive = new MemoryStream();
        using var data = new MemoryStream(new byte[100]);
        ZarLibrary.CreateArchiveFromReaders(goodArchive, [new("file", data)]);
        goodArchive.Position = 0;
        var writeFailure = new IOException("writer failure");
        using var writer = new FailingWriter(writeFailure);
        Assert.Same(writeFailure, Assert.Throws<IOException>(() =>
            ZarLibrary.ExtractSingleFileToWriter(goodArchive, "file", writer)));
        Assert.Equal(3, writer.Length);
    }

    [Fact]
    public void StreamingRejectsNulPathsAndOptions()
    {
        using var archive = new MemoryStream();
        using var input = new MemoryStream();
        Assert.Throws<ZarException>(() => ZarLibrary.CreateArchiveFromReaders(archive, [new("bad\0path", input)]));
        Assert.Throws<ZarException>(() => ZarLibrary.ExtractSingleFileToWriter(archive, "bad\0path", input));
        Assert.Throws<ZarException>(() => ZarLibrary.CreateArchiveFromReaders(archive, [], "{\0}"));
    }

    [Fact]
    public void CompressedStreamRoundTripAndResume()
    {
        using var wire = new MemoryStream();
        ZarStreamBlockId first, next;
        using (var writer = new ZarCompressedStream(wire))
        {
            Assert.Null(writer.LastWrittenBlock);
            writer.Write(Encoding.UTF8.GetBytes("first"));
            writer.Flush();
            first = Assert.IsType<ZarStreamBlockId>(writer.LastWrittenBlock);
            next = Assert.IsType<ZarStreamBlockId>(writer.NextWriteBlock);
            Assert.Equal(0U, first.BlockIndex);
            Assert.Equal(1U, next.BlockIndex);
            Assert.Equal(first.StreamId, next.StreamId);
        }
        using (var writer = new ZarCompressedStream(wire, nextWrite: next))
        {
            writer.Write(Encoding.UTF8.GetBytes("second"));
            writer.Flush();
        }
        wire.Position = 0;
        using (var reader = new ZarCompressedStream(wire))
        {
            var buffer = new byte[5];
            Assert.Equal(2, reader.Read(buffer, 0, 2));
            Assert.Null(reader.LastReadBlock);
            Assert.Equal(3, reader.Read(buffer, 2, 3));
            Assert.Equal("first", Encoding.UTF8.GetString(buffer));
            Assert.Equal(first, reader.LastReadBlock);
        }
        using (var reader = new ZarCompressedStream(wire, nextRead: next))
        using (var output = new MemoryStream())
        {
            reader.CopyTo(output);
            Assert.Equal("second", Encoding.UTF8.GetString(output.ToArray()));
        }
        Assert.True(wire.CanRead);
    }

    [Fact]
    public void CompressedStreamLegacyAndLargeWrites()
    {
        var data = Enumerable.Range(0, 2_100_000).Select(i => (byte)(i % 251)).ToArray();
        using var wire = new MemoryStream();
        using (var writer = new ZarCompressedStream(wire, legacy: true))
        {
            writer.Write(data, 0, data.Length);
            writer.Flush();
            Assert.Null(writer.LastWrittenBlock);
            Assert.Null(writer.NextWriteBlock);
        }
        using var shortReader = new ShortReader(wire.ToArray());
        using var reader = new ZarCompressedStream(shortReader, legacy: true);
        using var output = new MemoryStream();
        reader.CopyTo(output);
        Assert.Equal(data, output.ToArray());
        Assert.Null(reader.LastReadBlock);
        Assert.Throws<ArgumentException>(() => new ZarCompressedStream(wire, true, nextRead: new(Guid.Empty, 0)));
    }

    [Fact]
    public void CompressedStreamUsesExplicitCheckpoint()
    {
        var checkpoint = new ZarStreamBlockId(
            new Guid("00112233-4455-6677-8899-aabbccddeeff"), 19);
        using var wire = new MemoryStream();
        using (var writer = new ZarCompressedStream(wire, nextWrite: checkpoint))
        {
            writer.WriteByte(42);
            writer.Flush();
            Assert.Equal(checkpoint, writer.LastWrittenBlock);
        }
        wire.Position = 0;
        using var reader = new ZarCompressedStream(wire, nextRead: checkpoint);
        Assert.Equal(42, reader.ReadByte());
        Assert.Equal(checkpoint, reader.LastReadBlock);
    }

    [Fact]
    public void CompressedStreamErrorsLifetimeAndReentrancy()
    {
        var failure = new IOException("flush failure");
        using var transport = new FailingFlush(failure);
        var writer = new ZarCompressedStream(transport);
        writer.WriteByte(42);
        Assert.Same(failure, Assert.Throws<IOException>(() => writer.Flush()));
        Assert.Contains("resume on a new stream", Assert.Throws<ZarException>(() => writer.Flush()).Message);
        writer.Dispose();
        writer.Dispose();
        Assert.True(transport.CanWrite);
        Assert.False(writer.CanWrite);
        Assert.Throws<ObjectDisposedException>(() => writer.WriteByte(1));
        Assert.Throws<ObjectDisposedException>(() => writer.LastWrittenBlock);

        using var unflushed = new MemoryStream();
        using (var unused = new ZarCompressedStream(unflushed)) unused.WriteByte(1);
        Assert.Empty(unflushed.ToArray());

        using var reentrant = new ReentrantFlush();
        using var wrapper = new ZarCompressedStream(reentrant);
        reentrant.OnFlush = wrapper.Flush;
        Assert.Contains("reenter", Assert.Throws<InvalidOperationException>(() => wrapper.Flush()).Message);

        using var corrupt = new MemoryStream(Encoding.UTF8.GetBytes("invalid"), writable: false);
        using var reader = new ZarCompressedStream(corrupt);
        Assert.False(reader.CanWrite);
        Assert.Throws<NotSupportedException>(() => reader.WriteByte(1));
        Assert.Throws<ZarException>(() => reader.ReadByte());
    }

    [Fact]
    public void CompressedStreamPreservesCallbackExceptions()
    {
        var readFailure = new IOException("read failure");
        using var source = new FailingReader(readFailure);
        using var reader = new ZarCompressedStream(source);
        Assert.Same(readFailure, Assert.Throws<IOException>(() => reader.ReadByte()));

        var writeFailure = new IOException("write failure");
        using var destination = new FailingWriter(writeFailure);
        using var writer = new ZarCompressedStream(destination);
        writer.WriteByte(42);
        Assert.Same(writeFailure, Assert.Throws<IOException>(() => writer.Flush()));
        Assert.Null(writer.LastWrittenBlock);
        Assert.Contains("resume on a new stream", Assert.Throws<ZarException>(() => writer.Flush()).Message);
    }
}
