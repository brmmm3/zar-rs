using System.Net.Sockets;
using System.Runtime.ExceptionServices;
using System.Runtime.InteropServices;

namespace Zar;

/// <summary>Limits total reconnections after the initial connection attempt.</summary>
public sealed record ZarStreamRecoveryOptions
{
    public int MaxReconnects { get; init; } = 3;
    public TimeSpan ReconnectDelay { get; init; } = TimeSpan.FromMilliseconds(100);
}

public static partial class ZarLibrary
{
    [StructLayout(LayoutKind.Sequential)]
    private struct NativeRecoveryConnection
    {
        public NativeStream Stream;
        public IntPtr Flush;
        public IntPtr Release;
    }

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate int RecoveryConnectCallback(IntPtr context, out NativeRecoveryConnection connection);

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate void RecoveryReleaseCallback(IntPtr context);

    private static readonly RecoveryConnectCallback RecoveryConnectDelegate = RecoveryConnect;
    private static readonly RecoveryReleaseCallback RecoveryReleaseDelegate = RecoveryRelease;
    private static readonly ReadCallback RecoveryReadDelegate = RecoveryRead;
    private static readonly WriteCallback RecoveryWriteDelegate = RecoveryWrite;
    private static readonly FlushCallback RecoveryFlushDelegate = RecoveryFlush;
    private static readonly IntPtr RecoveryConnectPointer = Marshal.GetFunctionPointerForDelegate(RecoveryConnectDelegate);
    private static readonly IntPtr RecoveryReleasePointer = Marshal.GetFunctionPointerForDelegate(RecoveryReleaseDelegate);
    private static readonly IntPtr RecoveryReadPointer = Marshal.GetFunctionPointerForDelegate(RecoveryReadDelegate);
    private static readonly IntPtr RecoveryWritePointer = Marshal.GetFunctionPointerForDelegate(RecoveryWriteDelegate);
    private static readonly IntPtr RecoveryFlushPointer = Marshal.GetFunctionPointerForDelegate(RecoveryFlushDelegate);

    [DllImport(NativeName, CallingConvention = CallingConvention.Cdecl)]
    private static extern int czarlib_send_recoverable_stream(
        in NativeStream source, IntPtr context, IntPtr connector, nuint maxReconnects,
        ulong delayMilliseconds, out IntPtr error);

    [DllImport(NativeName, CallingConvention = CallingConvention.Cdecl)]
    private static extern int czarlib_receive_recoverable_stream(
        in NativeStream destination, IntPtr context, IntPtr connector, nuint maxReconnects,
        ulong delayMilliseconds, out IntPtr error);

    internal sealed class RecoveryCall(Func<Stream> connector)
    {
        public Func<Stream> Connector { get; } = connector;
        public ExceptionDispatchInfo? LastFailure { get; set; }
        public List<Exception> CleanupFailures { get; } = new();
        public bool CleanupRecordingFailed { get; private set; }

        public void RecordCleanup(Exception error)
        {
            try { CleanupFailures.Add(error); }
            catch (Exception) { CleanupRecordingFailed = true; }
        }

        public void Complete(int status, IntPtr error, StreamCall endpoint)
        {
            var message = TakeString(error);
            var failure = endpoint.Failure ?? (status == 0 ? null : LastFailure);
            if (failure == null && status != 0)
                failure = ExceptionDispatchInfo.Capture(new ZarException(status, message ?? $"czarlib failed with status {status}"));
            if (CleanupFailures.Count != 0 || CleanupRecordingFailed)
            {
                var failures = new List<Exception>();
                if (failure != null) failures.Add(failure.SourceException);
                failures.AddRange(CleanupFailures);
                var detail = CleanupRecordingFailed ? " (some cleanup errors could not be recorded)" : "";
                throw new AggregateException($"Recoverable transfer connection cleanup failed{detail}", failures);
            }
            failure?.Throw();
        }
    }

    private static int RecoveryStatus(Exception error)
    {
        for (Exception? current = error; current != null; current = current.InnerException)
        {
            if (current is EndOfStreamException) return 2;
            if (current is TimeoutException) return 8;
            if (current is SocketException socket)
            {
                return socket.SocketErrorCode switch
                {
                    SocketError.ConnectionAborted => 4,
                    SocketError.ConnectionReset or SocketError.NetworkReset => 5,
                    SocketError.ConnectionRefused => 6,
                    SocketError.NotConnected or SocketError.Shutdown => 7,
                    SocketError.TimedOut => 8,
                    SocketError.WouldBlock or SocketError.TryAgain => 9,
                    _ => 1,
                };
            }
        }
        return 1;
    }

    private static int RecoveryConnect(IntPtr context, out NativeRecoveryConnection connection)
    {
        connection = default;
        RecoveryCall? recovery = null;
        StreamCall? call = null;
        Stream? stream = null;
        try
        {
            recovery = (RecoveryCall)GCHandle.FromIntPtr(context).Target!;
            stream = recovery.Connector() ?? throw new InvalidOperationException("Recovery connector returned null");
            if (!stream.CanRead || !stream.CanWrite)
                throw new ArgumentException("Recovery connection must be readable and writable");
            call = new StreamCall { Recovery = recovery };
            var native = call.Add(stream);
            native.Read = RecoveryReadPointer;
            native.Write = RecoveryWritePointer;
            native.Seek = IntPtr.Zero;
            connection = new NativeRecoveryConnection
            {
                Stream = native,
                Flush = RecoveryFlushPointer,
                Release = RecoveryReleasePointer,
            };
            recovery.LastFailure = null;
            return 0;
        }
        catch (Exception ex)
        {
            if (recovery != null)
            {
                recovery.LastFailure = ExceptionDispatchInfo.Capture(ex);
                if (stream != null)
                {
                    try { stream.Dispose(); }
                    catch (Exception cleanup) { recovery.RecordCleanup(cleanup); }
                }
            }
            try { call?.Dispose(); }
            catch (Exception cleanup) { recovery?.RecordCleanup(cleanup); }
            return RecoveryStatus(ex);
        }
    }

    private static int RecoveryCallbackStatus(IntPtr context, int status)
    {
        if (status == 0) return 0;
        StreamContext? state = null;
        try
        {
            state = (StreamContext)GCHandle.FromIntPtr(context).Target!;
            var failure = state.Call.Failure ?? ExceptionDispatchInfo.Capture(new IOException("Recovery callback failed"));
            state.Call.Recovery!.LastFailure = failure;
            return RecoveryStatus(failure.SourceException);
        }
        catch (Exception ex)
        {
            if (state?.Call.Recovery is { } recovery) recovery.LastFailure = ExceptionDispatchInfo.Capture(ex);
            return 1;
        }
    }

    private static int RecoveryRead(IntPtr context, IntPtr buffer, nuint length, out nuint count)
    {
        var status = ReadStream(context, buffer, length, out count);
        return RecoveryCallbackStatus(context, status);
    }

    private static int RecoveryWrite(IntPtr context, IntPtr buffer, nuint length, out nuint count)
    {
        var status = WriteStream(context, buffer, length, out count);
        return RecoveryCallbackStatus(context, status);
    }

    private static int RecoveryFlush(IntPtr context) => RecoveryCallbackStatus(context, FlushStream(context));

    private static void RecoveryRelease(IntPtr context)
    {
        StreamContext? state = null;
        try
        {
            state = (StreamContext)GCHandle.FromIntPtr(context).Target!;
            state.Stream.Dispose();
        }
        catch (Exception ex) { state?.Call.Recovery?.RecordCleanup(ex); }
        finally
        {
            try { state?.Call.Dispose(); }
            catch (Exception ex) { state?.Call.Recovery?.RecordCleanup(ex); }
        }
    }

    private static void RecoverableTransfer(Stream endpoint, Func<Stream> connector,
        ZarStreamRecoveryOptions? options, bool sending)
    {
        ArgumentNullException.ThrowIfNull(endpoint);
        ArgumentNullException.ThrowIfNull(connector);
        options ??= new ZarStreamRecoveryOptions();
        ArgumentOutOfRangeException.ThrowIfNegative(options.MaxReconnects);
        if (options.ReconnectDelay < TimeSpan.Zero || options.ReconnectDelay.Ticks % TimeSpan.TicksPerMillisecond != 0)
            throw new ArgumentOutOfRangeException(nameof(options), "Reconnect delay must be a nonnegative whole number of milliseconds");
        if (sending && !endpoint.CanRead) throw new ArgumentException("Source must be readable", nameof(endpoint));
        if (!sending && !endpoint.CanWrite) throw new ArgumentException("Destination must be writable", nameof(endpoint));

        var recovery = new RecoveryCall(connector);
        using var call = new StreamCall();
        var native = call.Add(endpoint);
        var handle = GCHandle.Alloc(recovery);
        try
        {
            var context = GCHandle.ToIntPtr(handle);
            var delay = checked((ulong)(options.ReconnectDelay.Ticks / TimeSpan.TicksPerMillisecond));
            int status;
            IntPtr error;
            if (sending)
                status = czarlib_send_recoverable_stream(in native, context, RecoveryConnectPointer,
                    (nuint)options.MaxReconnects, delay, out error);
            else
                status = czarlib_receive_recoverable_stream(in native, context, RecoveryConnectPointer,
                    (nuint)options.MaxReconnects, delay, out error);
            recovery.Complete(status, error, call);
        }
        finally { handle.Free(); }
    }

    /// <summary>Sends a source over fresh connections supplied by the connector. The source remains open.</summary>
    public static void SendRecoverableStream(Stream source, Func<Stream> connector, ZarStreamRecoveryOptions? options = null) =>
        RecoverableTransfer(source, connector, options, true);

    /// <summary>Receives a transfer into the destination, which remains open and is not flushed.</summary>
    public static void ReceiveRecoverableStream(Stream destination, Func<Stream> connector, ZarStreamRecoveryOptions? options = null) =>
        RecoverableTransfer(destination, connector, options, false);
}
