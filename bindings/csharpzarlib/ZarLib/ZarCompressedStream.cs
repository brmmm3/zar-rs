using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

namespace Zar;

/// <summary>Identifies a transport block within one transfer direction.</summary>
public readonly record struct ZarStreamBlockId(Guid StreamId, uint BlockIndex);

public static partial class ZarLibrary
{
    [StructLayout(LayoutKind.Sequential)]
    internal struct NativeBlockId
    {
        public uint Part0, Part1, Part2, Part3, BlockIndex;

        public static NativeBlockId FromManaged(ZarStreamBlockId value)
        {
            var bytes = value.StreamId.ToByteArray();
            return new NativeBlockId
            {
                Part0 = BitConverter.ToUInt32(bytes, 0), Part1 = BitConverter.ToUInt32(bytes, 4),
                Part2 = BitConverter.ToUInt32(bytes, 8), Part3 = BitConverter.ToUInt32(bytes, 12),
                BlockIndex = value.BlockIndex,
            };
        }

        public readonly ZarStreamBlockId ToManaged()
        {
            var bytes = new byte[16];
            BitConverter.GetBytes(Part0).CopyTo(bytes, 0);
            BitConverter.GetBytes(Part1).CopyTo(bytes, 4);
            BitConverter.GetBytes(Part2).CopyTo(bytes, 8);
            BitConverter.GetBytes(Part3).CopyTo(bytes, 12);
            return new ZarStreamBlockId(new Guid(bytes), BlockIndex);
        }
    }

    [DllImport(NativeName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int czarlib_compressed_stream_new(
        in NativeStream transport, IntPtr flush, int legacy, IntPtr nextWrite, IntPtr nextRead,
        out IntPtr result, out IntPtr error);

    [DllImport(NativeName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int czarlib_compressed_stream_read(
        CompressedStreamHandle stream, IntPtr buffer, nuint capacity, out nuint count, out IntPtr error);

    [DllImport(NativeName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int czarlib_compressed_stream_write(
        CompressedStreamHandle stream, IntPtr buffer, nuint length, out nuint count, out IntPtr error);

    [DllImport(NativeName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int czarlib_compressed_stream_flush(CompressedStreamHandle stream, out IntPtr error);

    [DllImport(NativeName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int czarlib_compressed_stream_block_id(
        CompressedStreamHandle stream, int which, out NativeBlockId id, out int present, out IntPtr error);

    [DllImport(NativeName, CallingConvention = CallingConvention.Cdecl)]
    internal static extern void czarlib_compressed_stream_free(IntPtr stream);

    internal sealed class CompressedStreamHandle : SafeHandleZeroOrMinusOneIsInvalid
    {
        private readonly StreamCall _call;

        public CompressedStreamHandle(IntPtr handle, StreamCall call) : base(true)
        {
            _call = call;
            SetHandle(handle);
        }

        protected override bool ReleaseHandle()
        {
            czarlib_compressed_stream_free(handle);
            _call.Dispose();
            return true;
        }
    }
}

/// <summary>
/// A compressed, checksummed transport over a caller-owned stream. Dispose does
/// not flush or close the transport. Calls are serialized; callbacks must not
/// reenter this wrapper.
/// </summary>
public sealed class ZarCompressedStream : Stream
{
    private readonly object _gate = new();
    private readonly ZarLibrary.StreamCall _call;
    private readonly ZarLibrary.CompressedStreamHandle _handle;
    private readonly bool _readable;
    private readonly bool _writable;
    private bool _disposed;
    private bool _inUse;

    /// <summary>Creates a transport; checkpoints resume identified streams, not legacy streams.</summary>
    public ZarCompressedStream(Stream transport, bool legacy = false,
        ZarStreamBlockId? nextWrite = null, ZarStreamBlockId? nextRead = null)
    {
        ArgumentNullException.ThrowIfNull(transport);
        _readable = transport.CanRead;
        _writable = transport.CanWrite;
        if (!_readable && !_writable) throw new ArgumentException("Transport must be readable or writable", nameof(transport));
        if (legacy && (nextWrite.HasValue || nextRead.HasValue))
            throw new ArgumentException("Legacy streams cannot resume with block IDs");
        _call = new ZarLibrary.StreamCall();
        IntPtr writeId = IntPtr.Zero, readId = IntPtr.Zero, handle = IntPtr.Zero;
        try
        {
            var native = _call.Add(transport);
            writeId = AllocateId(nextWrite);
            readId = AllocateId(nextRead);
            var status = ZarLibrary.czarlib_compressed_stream_new(in native,
                _writable ? ZarLibrary.FlushPointer : IntPtr.Zero, legacy ? 1 : 0,
                writeId, readId, out handle, out var error);
            _call.Complete(status, error);
            _handle = new ZarLibrary.CompressedStreamHandle(handle, _call);
            handle = IntPtr.Zero;
        }
        catch
        {
            if (handle != IntPtr.Zero) ZarLibrary.czarlib_compressed_stream_free(handle);
            _call.Dispose();
            throw;
        }
        finally
        {
            Marshal.FreeHGlobal(writeId);
            Marshal.FreeHGlobal(readId);
        }
    }

    private static IntPtr AllocateId(ZarStreamBlockId? id)
    {
        if (!id.HasValue) return IntPtr.Zero;
        var pointer = Marshal.AllocHGlobal(Marshal.SizeOf<ZarLibrary.NativeBlockId>());
        try { Marshal.StructureToPtr(ZarLibrary.NativeBlockId.FromManaged(id.Value), pointer, false); }
        catch { Marshal.FreeHGlobal(pointer); throw; }
        return pointer;
    }

    private void Enter()
    {
        ObjectDisposedException.ThrowIf(_disposed, this);
        if (_inUse) throw new InvalidOperationException("Compressed stream callbacks cannot reenter the stream");
        _inUse = true;
        _call.Failure = null;
    }

    private static void ValidateBuffer(byte[] buffer, int offset, int count)
    {
        ArgumentNullException.ThrowIfNull(buffer);
        ArgumentOutOfRangeException.ThrowIfNegative(offset);
        ArgumentOutOfRangeException.ThrowIfNegative(count);
        if (offset > buffer.Length - count) throw new ArgumentException("Offset and count exceed the buffer");
    }

    public override bool CanRead => !_disposed && _readable;
    public override bool CanWrite => !_disposed && _writable;
    public override bool CanSeek => false;
    public override long Length => throw new NotSupportedException();
    public override long Position { get => throw new NotSupportedException(); set => throw new NotSupportedException(); }
    public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
    public override void SetLength(long value) => throw new NotSupportedException();

    public override int Read(byte[] buffer, int offset, int count)
    {
        ValidateBuffer(buffer, offset, count);
        lock (_gate)
        {
            Enter();
            try
            {
                if (!_readable) throw new NotSupportedException("Transport is not readable");
                var pin = default(GCHandle);
                try
                {
                    if (count != 0) pin = GCHandle.Alloc(buffer, GCHandleType.Pinned);
                    var pointer = count == 0 ? IntPtr.Zero : IntPtr.Add(pin.AddrOfPinnedObject(), offset);
                    var status = ZarLibrary.czarlib_compressed_stream_read(_handle, pointer, (nuint)count,
                        out var read, out var error);
                    _call.Complete(status, error);
                    return checked((int)read);
                }
                finally { if (pin.IsAllocated) pin.Free(); }
            }
            finally { _inUse = false; }
        }
    }

    public override void Write(byte[] buffer, int offset, int count)
    {
        ValidateBuffer(buffer, offset, count);
        lock (_gate)
        {
            Enter();
            try
            {
                if (!_writable) throw new NotSupportedException("Transport is not writable");
                var pin = default(GCHandle);
                try
                {
                    if (count != 0) pin = GCHandle.Alloc(buffer, GCHandleType.Pinned);
                    var total = 0;
                    do
                    {
                        var pointer = count == 0 ? IntPtr.Zero : IntPtr.Add(pin.AddrOfPinnedObject(), offset + total);
                        var status = ZarLibrary.czarlib_compressed_stream_write(_handle, pointer, (nuint)(count - total),
                            out var written, out var error);
                        _call.Complete(status, error);
                        if (written == 0 && total != count) throw new IOException("Compressed stream made no write progress");
                        total += checked((int)written);
                    } while (total < count);
                }
                finally { if (pin.IsAllocated) pin.Free(); }
            }
            finally { _inUse = false; }
        }
    }

    public override void Flush()
    {
        lock (_gate)
        {
            Enter();
            try
            {
                var status = ZarLibrary.czarlib_compressed_stream_flush(_handle, out var error);
                _call.Complete(status, error);
            }
            finally { _inUse = false; }
        }
    }

    private ZarStreamBlockId? GetBlockId(int which)
    {
        lock (_gate)
        {
            Enter();
            try
            {
                var status = ZarLibrary.czarlib_compressed_stream_block_id(_handle, which, out var id,
                    out var present, out var error);
                _call.Complete(status, error);
                return present != 0 ? id.ToManaged() : null;
            }
            finally { _inUse = false; }
        }
    }

    public ZarStreamBlockId? LastWrittenBlock => GetBlockId(0);
    public ZarStreamBlockId? LastReadBlock => GetBlockId(1);
    public ZarStreamBlockId? NextWriteBlock => GetBlockId(2);

    protected override void Dispose(bool disposing)
    {
        lock (_gate)
        {
            if (_inUse) throw new InvalidOperationException("Compressed stream callbacks cannot reenter the stream");
            if (!_disposed)
            {
                _disposed = true;
                _handle.Dispose();
            }
        }
        base.Dispose(disposing);
    }
}
