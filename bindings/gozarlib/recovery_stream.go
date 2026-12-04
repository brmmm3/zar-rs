package gozarlib

/*
#include "stream_bridge.h"
*/
import "C"

import (
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"runtime/cgo"
	"sync"
	"syscall"
	"time"
)

// StreamRecoveryOptions limits total reconnections after the initial attempt.
// ReconnectDelay must be a nonnegative whole number of milliseconds.
type StreamRecoveryOptions struct {
	MaxReconnects  int
	ReconnectDelay time.Duration
}

// RecoveryConnector establishes a fresh connection to the same authenticated
// peer on each call. It must configure any desired I/O timeouts.
type RecoveryConnector func() (io.ReadWriteCloser, error)

type recoveryState struct {
	mu        sync.Mutex
	connector RecoveryConnector
	lastErr   error
	closeErrs []error
}

func (s *recoveryState) setError(err error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.lastErr = err
}

func (s *recoveryState) addCloseError(err error) {
	if err != nil {
		s.mu.Lock()
		defer s.mu.Unlock()
		s.closeErrs = append(s.closeErrs, err)
	}
}

func closeRecoveryConnection(conn io.Closer) (err error) {
	defer func() {
		if p := recover(); p != nil {
			err = fmt.Errorf("recovery connection close panic: %v", p)
		}
	}()
	return conn.Close()
}

func recoveryStatus(err error) C.int {
	switch {
	case errors.Is(err, io.ErrUnexpectedEOF), errors.Is(err, io.EOF):
		return C.CZARLIB_RECOVERY_UNEXPECTED_EOF
	case errors.Is(err, syscall.EPIPE), errors.Is(err, io.ErrClosedPipe):
		return C.CZARLIB_RECOVERY_BROKEN_PIPE
	case errors.Is(err, syscall.ECONNABORTED):
		return C.CZARLIB_RECOVERY_CONNECTION_ABORTED
	case errors.Is(err, syscall.ECONNRESET):
		return C.CZARLIB_RECOVERY_CONNECTION_RESET
	case errors.Is(err, syscall.ECONNREFUSED):
		return C.CZARLIB_RECOVERY_CONNECTION_REFUSED
	case errors.Is(err, syscall.ENOTCONN), errors.Is(err, net.ErrClosed):
		return C.CZARLIB_RECOVERY_NOT_CONNECTED
	case errors.Is(err, os.ErrDeadlineExceeded):
		return C.CZARLIB_RECOVERY_TIMED_OUT
	case errors.Is(err, syscall.EAGAIN):
		return C.CZARLIB_RECOVERY_WOULD_BLOCK
	default:
		var netErr net.Error
		if errors.As(err, &netErr) && netErr.Timeout() {
			return C.CZARLIB_RECOVERY_TIMED_OUT
		}
		return C.CZARLIB_RECOVERY_ERROR
	}
}

//export goRecoveryConnect
func goRecoveryConnect(handle C.uintptr_t, output *C.uintptr_t) (status C.int) {
	state := cgo.Handle(handle).Value().(*recoveryState)
	defer func() {
		if p := recover(); p != nil {
			state.setError(fmt.Errorf("recovery connector panic: %v", p))
			status = C.CZARLIB_RECOVERY_ERROR
		}
	}()
	*output = 0
	conn, err := state.connector()
	if err != nil {
		if conn != nil {
			state.addCloseError(closeRecoveryConnection(conn))
		}
		state.setError(err)
		return recoveryStatus(err)
	}
	if conn == nil {
		state.setError(errors.New("recovery connector returned a nil connection"))
		return C.CZARLIB_RECOVERY_ERROR
	}
	state.setError(nil)
	stream := &streamState{reader: conn, writer: conn, closer: conn, strictWrite: true, recovery: state}
	*output = C.uintptr_t(cgo.NewHandle(stream))
	return C.CZARLIB_RECOVERY_OK
}

func recoveryCallbackResult(handle C.uintptr_t, status C.int) (result C.int) {
	if status == 0 {
		return status
	}
	stream := cgo.Handle(handle).Value().(*streamState)
	defer func() {
		if p := recover(); p != nil {
			stream.recovery.setError(fmt.Errorf("recovery callback panic: %v", p))
			result = C.CZARLIB_RECOVERY_ERROR
		}
	}()
	stream.mu.Lock()
	err := stream.err
	stream.mu.Unlock()
	if err == nil {
		err = errors.New("recovery callback failed")
	}
	stream.recovery.setError(err)
	return recoveryStatus(err)
}

//export goRecoveryRead
func goRecoveryRead(handle C.uintptr_t, ptr *C.uchar, size C.size_t, count *C.size_t) C.int {
	return recoveryCallbackResult(handle, goStreamRead(handle, ptr, size, count))
}

//export goRecoveryWrite
func goRecoveryWrite(handle C.uintptr_t, ptr *C.uchar, size C.size_t, count *C.size_t) C.int {
	return recoveryCallbackResult(handle, goStreamWrite(handle, ptr, size, count))
}

//export goRecoveryFlush
func goRecoveryFlush(handle C.uintptr_t) C.int {
	return recoveryCallbackResult(handle, goStreamFlush(handle))
}

//export goRecoveryRelease
func goRecoveryRelease(handle C.uintptr_t) {
	h := cgo.Handle(handle)
	stream := h.Value().(*streamState)
	defer h.Delete()
	stream.recovery.addCloseError(closeRecoveryConnection(stream.closer))
}

func recoverableTransfer(endpoint *nativeStream, connector RecoveryConnector, options *StreamRecoveryOptions, sending bool) error {
	if connector == nil {
		return errors.New("recovery connector is nil")
	}
	config := StreamRecoveryOptions{MaxReconnects: 3, ReconnectDelay: 100 * time.Millisecond}
	if options != nil {
		config = *options
	}
	if config.MaxReconnects < 0 || config.ReconnectDelay < 0 || config.ReconnectDelay%time.Millisecond != 0 {
		return errors.New("recovery options require nonnegative reconnects and a nonnegative whole-millisecond delay")
	}
	state := &recoveryState{connector: connector}
	handle := cgo.NewHandle(state)
	defer handle.Delete()
	var message *C.char
	var status C.int
	if sending {
		status = C.go_send_recoverable_stream(&endpoint.value, C.uintptr_t(handle),
			C.size_t(config.MaxReconnects), C.uint64_t(config.ReconnectDelay/time.Millisecond), &message)
	} else {
		status = C.go_receive_recoverable_stream(&endpoint.value, C.uintptr_t(handle),
			C.size_t(config.MaxReconnects), C.uint64_t(config.ReconnectDelay/time.Millisecond), &message)
	}
	err := streamResult(status, message, endpoint)
	state.mu.Lock()
	defer state.mu.Unlock()
	if status != 0 {
		err = errors.Join(err, state.lastErr)
	}
	return errors.Join(append([]error{err}, state.closeErrs...)...)
}

// SendRecoverableStream sends source over reconnectable bidirectional streams.
// The connector's connections are closed on completion or before reconnecting;
// source is never closed. A nil options pointer selects three retries and 100 ms.
func SendRecoverableStream(source io.Reader, connector RecoveryConnector, options *StreamRecoveryOptions) error {
	if source == nil {
		return errors.New("recovery source is nil")
	}
	stream, err := newNativeStream(&streamState{reader: source})
	if err != nil {
		return err
	}
	defer stream.close()
	return recoverableTransfer(stream, connector, options, true)
}

// ReceiveRecoverableStream writes a recoverable transfer to destination.
// The connector's connections are closed on completion or before reconnecting;
// destination is neither flushed nor closed.
func ReceiveRecoverableStream(destination io.Writer, connector RecoveryConnector, options *StreamRecoveryOptions) error {
	if destination == nil {
		return errors.New("recovery destination is nil")
	}
	stream, err := newNativeStream(&streamState{writer: destination, strictWrite: true})
	if err != nil {
		return err
	}
	defer stream.close()
	return recoverableTransfer(stream, connector, options, false)
}
