package gozarlib

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"net"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

type recoveryTestConn struct {
	net.Conn
	fault    string
	writes   int
	closes   *atomic.Int32
	closeErr error
}

func (c *recoveryTestConn) Read(p []byte) (int, error) {
	n, err := c.Conn.Read(p)
	if c.fault == "lost_ack" && n > 0 {
		c.fault = ""
		c.Conn.Close()
		return 0, syscall.ECONNRESET
	}
	return n, err
}

func (c *recoveryTestConn) Write(p []byte) (int, error) {
	c.writes++
	if c.fault == "partial" && c.writes > 1 {
		n, err := c.Conn.Write(p[:min(len(p), 20)])
		if err != nil {
			return n, err
		}
		c.fault = ""
		c.Conn.Close()
		return n, syscall.ECONNRESET
	}
	return c.Conn.Write(p)
}

func (c *recoveryTestConn) Close() error {
	c.closes.Add(1)
	return errors.Join(c.Conn.Close(), c.closeErr)
}

func (c *recoveryTestConn) Flush() error {
	if c.fault == "flush" {
		c.fault = ""
		c.Conn.Close()
		return syscall.ECONNRESET
	}
	return nil
}

func TestRecoverableStreamRoundTrip(t *testing.T) {
	for _, fault := range []string{"none", "partial", "lost_ack", "connect", "flush"} {
		t.Run(fault, func(t *testing.T) {
			var senderCloses, receiverCloses atomic.Int32
			var senderAttempts, receiverAttempts atomic.Int32
			pairs := make(chan net.Conn, 4)
			sender := func() (io.ReadWriteCloser, error) {
				attempt := senderAttempts.Add(1)
				if fault == "connect" && attempt == 1 {
					return nil, fmt.Errorf("temporary: %w", syscall.ECONNREFUSED)
				}
				left, right := net.Pipe()
				deadline := time.Now().Add(5 * time.Second)
				if err := left.SetDeadline(deadline); err != nil {
					return nil, err
				}
				if err := right.SetDeadline(deadline); err != nil {
					return nil, err
				}
				pairs <- right
				connFault := ""
				if attempt == 1 {
					connFault = fault
				}
				return &recoveryTestConn{Conn: left, fault: connFault, closes: &senderCloses}, nil
			}
			receiver := func() (io.ReadWriteCloser, error) {
				receiverAttempts.Add(1)
				select {
				case conn := <-pairs:
					return &recoveryTestConn{Conn: conn, closes: &receiverCloses}, nil
				case <-time.After(5 * time.Second):
					return nil, osDeadlineError{}
				}
			}
			payload := bytes.Repeat([]byte("recoverable payload"), 60000)
			var output bytes.Buffer
			received := make(chan error, 1)
			opts := &StreamRecoveryOptions{MaxReconnects: 3}
			go func() { received <- ReceiveRecoverableStream(&output, receiver, opts) }()
			if err := SendRecoverableStream(bytes.NewReader(payload), sender, opts); err != nil {
				t.Fatal(err)
			}
			if err := <-received; err != nil {
				t.Fatal(err)
			}
			if !bytes.Equal(payload, output.Bytes()) {
				t.Fatal("received bytes differ or were duplicated")
			}
			want := int32(1)
			if fault == "partial" || fault == "lost_ack" || fault == "flush" {
				want = 2
			}
			if senderCloses.Load() != want || receiverCloses.Load() != want || receiverAttempts.Load() != want {
				t.Fatalf("release counts: sender=%d receiver=%d receiver attempts=%d", senderCloses.Load(), receiverCloses.Load(), receiverAttempts.Load())
			}
			expectedAttempts := want
			if fault == "connect" {
				expectedAttempts++
			}
			if senderAttempts.Load() != expectedAttempts {
				t.Fatalf("sender attempts: %d", senderAttempts.Load())
			}
		})
	}
}

type osDeadlineError struct{}

func (osDeadlineError) Error() string   { return "test deadline exceeded" }
func (osDeadlineError) Timeout() bool   { return true }
func (osDeadlineError) Temporary() bool { return true }

func TestRecoverableStreamErrors(t *testing.T) {
	opts := &StreamRecoveryOptions{MaxReconnects: 2}
	attempts := 0
	refused := fmt.Errorf("offline: %w", syscall.ECONNREFUSED)
	err := SendRecoverableStream(strings.NewReader("data"), func() (io.ReadWriteCloser, error) {
		attempts++
		return nil, refused
	}, opts)
	if !errors.Is(err, refused) || attempts != 3 {
		t.Fatalf("connector retry error: %v, attempts %d", err, attempts)
	}
	var closed atomic.Int32
	reset := fmt.Errorf("write reset: %w", syscall.ECONNRESET)
	err = SendRecoverableStream(strings.NewReader("data"), func() (io.ReadWriteCloser, error) {
		return &failingRecoveryConn{err: reset, closes: &closed}, nil
	}, opts)
	if !errors.Is(err, reset) || closed.Load() != 3 {
		t.Fatalf("transport retry error: %v, closes %d", err, closed.Load())
	}
	closed.Store(0)
	err = SendRecoverableStream(strings.NewReader("data"), func() (io.ReadWriteCloser, error) {
		return &failingRecoveryConn{closes: &closed, panicClose: true}, refused
	}, &StreamRecoveryOptions{})
	if !errors.Is(err, refused) || err == nil || !strings.Contains(err.Error(), "close panic") || closed.Load() != 1 {
		t.Fatalf("failed connector cleanup: %v, closes %d", err, closed.Load())
	}
	marker := errors.New("source failure")
	err = SendRecoverableStream(errorReader{marker}, func() (io.ReadWriteCloser, error) {
		t.Fatal("connector called after source error")
		return nil, nil
	}, opts)
	if !errors.Is(err, marker) {
		t.Fatalf("source error not preserved: %v", err)
	}
	err = ReceiveRecoverableStream(&bytes.Buffer{}, func() (io.ReadWriteCloser, error) {
		panic("connector problem")
	}, opts)
	if err == nil || !strings.Contains(err.Error(), "connector panic") {
		t.Fatalf("connector panic not surfaced: %v", err)
	}
	if err := SendRecoverableStream(nil, nil, nil); err == nil {
		t.Fatal("nil source accepted")
	}
	if err := ReceiveRecoverableStream(&bytes.Buffer{}, nil, nil); err == nil {
		t.Fatal("nil connector accepted")
	}
	for _, invalid := range []StreamRecoveryOptions{
		{MaxReconnects: -1}, {ReconnectDelay: -time.Millisecond}, {ReconnectDelay: time.Nanosecond},
	} {
		if err := SendRecoverableStream(strings.NewReader(""), func() (io.ReadWriteCloser, error) {
			t.Fatal("connector called with invalid options")
			return nil, nil
		}, &invalid); err == nil {
			t.Fatalf("invalid options accepted: %+v", invalid)
		}
	}
}

type errorReader struct{ err error }

func (r errorReader) Read([]byte) (int, error) { return 0, r.err }

type failingRecoveryConn struct {
	err        error
	closes     *atomic.Int32
	panicClose bool
}

func (c *failingRecoveryConn) Read([]byte) (int, error)  { return 0, c.err }
func (c *failingRecoveryConn) Write([]byte) (int, error) { return 0, c.err }
func (c *failingRecoveryConn) Close() error {
	c.closes.Add(1)
	if c.panicClose {
		panic("close failed")
	}
	return nil
}

type errorWriter struct{ err error }

func (w errorWriter) Write([]byte) (int, error) { return 0, w.err }

func TestRecoverableStreamDestinationError(t *testing.T) {
	left, right := net.Pipe()
	deadline := time.Now().Add(5 * time.Second)
	left.SetDeadline(deadline)
	right.SetDeadline(deadline)
	var closes atomic.Int32
	marker := errors.New("destination failure")
	sent := make(chan error, 1)
	go func() {
		sent <- SendRecoverableStream(strings.NewReader("data"), func() (io.ReadWriteCloser, error) {
			return &recoveryTestConn{Conn: left, closes: &closes}, nil
		}, &StreamRecoveryOptions{})
	}()
	err := ReceiveRecoverableStream(errorWriter{marker}, func() (io.ReadWriteCloser, error) {
		return &recoveryTestConn{Conn: right, closes: &closes}, nil
	}, &StreamRecoveryOptions{})
	if !errors.Is(err, marker) {
		t.Fatalf("destination error not preserved: %v", err)
	}
	if err := <-sent; err == nil {
		t.Fatal("sender succeeded after destination failure")
	}
	if closes.Load() != 2 {
		t.Fatalf("connections closed %d times", closes.Load())
	}
}

func TestRecoverableStreamReportsCloseErrors(t *testing.T) {
	left, right := net.Pipe()
	deadline := time.Now().Add(5 * time.Second)
	left.SetDeadline(deadline)
	right.SetDeadline(deadline)
	var closes atomic.Int32
	closeErr := errors.New("close failed")
	received := make(chan error, 1)
	go func() {
		received <- ReceiveRecoverableStream(&bytes.Buffer{}, func() (io.ReadWriteCloser, error) {
			return &recoveryTestConn{Conn: right, closes: &closes}, nil
		}, &StreamRecoveryOptions{})
	}()
	err := SendRecoverableStream(strings.NewReader("data"), func() (io.ReadWriteCloser, error) {
		return &recoveryTestConn{Conn: left, closes: &closes, closeErr: closeErr}, nil
	}, &StreamRecoveryOptions{})
	if !errors.Is(err, closeErr) {
		t.Fatalf("close error not preserved: %v", err)
	}
	if err := <-received; err != nil {
		t.Fatal(err)
	}
	if closes.Load() != 2 {
		t.Fatalf("connections closed %d times", closes.Load())
	}
}
