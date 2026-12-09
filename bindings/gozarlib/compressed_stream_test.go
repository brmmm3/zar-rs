package gozarlib

import (
	"bufio"
	"bytes"
	"errors"
	"io"
	"strings"
	"sync"
	"testing"
)

func TestCompressedStreamRoundTripAndResume(t *testing.T) {
	var wire bytes.Buffer
	buffered := bufio.NewWriter(&wire)
	writer, err := NewCompressedStream(nil, buffered, CompressedStreamOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if _, ok, err := writer.LastWrittenBlock(); ok || err != nil {
		t.Fatalf("initial block: present=%v err=%v", ok, err)
	}
	if _, err := writer.Write([]byte("first")); err != nil {
		t.Fatal(err)
	}
	if wire.Len() != 0 {
		t.Fatal("data written before flush")
	}
	if err := writer.Flush(); err != nil {
		t.Fatal(err)
	}
	if wire.Len() == 0 {
		t.Fatal("underlying buffered writer was not flushed")
	}
	first, ok, err := writer.LastWrittenBlock()
	if err != nil || !ok || first.BlockIndex != 0 {
		t.Fatalf("first block: %+v %v %v", first, ok, err)
	}
	next, ok, err := writer.NextWriteBlock()
	if err != nil || !ok || next.BlockIndex != 1 || next.StreamID != first.StreamID {
		t.Fatalf("next block: %+v %v %v", next, ok, err)
	}
	if err := writer.Close(); err != nil {
		t.Fatal(err)
	}
	writer, err = NewCompressedStream(nil, buffered, CompressedStreamOptions{NextWrite: &next})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := writer.Write([]byte("second")); err != nil {
		t.Fatal(err)
	}
	if err := writer.Flush(); err != nil {
		t.Fatal(err)
	}
	if err := writer.Close(); err != nil {
		t.Fatal(err)
	}

	reader, err := NewCompressedStream(&wire, nil, CompressedStreamOptions{})
	if err != nil {
		t.Fatal(err)
	}
	p := make([]byte, 5)
	if n, err := reader.Read(p[:2]); n != 2 || err != nil {
		t.Fatalf("partial read: %d %v", n, err)
	}
	if _, ok, err := reader.LastReadBlock(); ok || err != nil {
		t.Fatalf("partial block: present=%v err=%v", ok, err)
	}
	if n, err := reader.Read(p[2:]); n != 3 || err != nil || string(p) != "first" {
		t.Fatalf("first read: %d %q %v", n, p, err)
	}
	got, ok, err := reader.LastReadBlock()
	if err != nil || !ok || got != first {
		t.Fatalf("last read: %+v %v %v", got, ok, err)
	}
	if err := reader.Close(); err != nil {
		t.Fatal(err)
	}
	reader, err = NewCompressedStream(&wire, nil, CompressedStreamOptions{NextRead: &next})
	if err != nil {
		t.Fatal(err)
	}
	result, err := io.ReadAll(reader)
	if err != nil || string(result) != "second" {
		t.Fatalf("resumed read: %q %v", result, err)
	}
	if err := reader.Close(); err != nil {
		t.Fatal(err)
	}
}

func TestCompressedStreamLegacyAndLargeWrite(t *testing.T) {
	data := bytes.Repeat([]byte("large data"), 220000)
	var wire bytes.Buffer
	writer, err := NewCompressedStream(nil, &wire, CompressedStreamOptions{Legacy: true})
	if err != nil {
		t.Fatal(err)
	}
	if n, err := writer.Write(data); err != nil || n != len(data) {
		t.Fatalf("write: %d %v", n, err)
	}
	if err := writer.Flush(); err != nil {
		t.Fatal(err)
	}
	if _, ok, err := writer.NextWriteBlock(); ok || err != nil {
		t.Fatalf("legacy block: present=%v err=%v", ok, err)
	}
	writer.Close()
	reader, err := NewCompressedStream(&shortReader{data: wire.Bytes()}, nil, CompressedStreamOptions{Legacy: true})
	if err != nil {
		t.Fatal(err)
	}
	result, err := io.ReadAll(reader)
	if err != nil || !bytes.Equal(result, data) {
		t.Fatalf("legacy round trip: bytes=%d error=%v", len(result), err)
	}
	reader.Close()
}

type failFlushWriter struct{ bytes.Buffer }

func (*failFlushWriter) Flush() error { return errStreamTest }

type fullErrorWriter struct{}

func (fullErrorWriter) Write(p []byte) (int, error) { return len(p), errStreamTest }

func TestCompressedStreamErrorsAndClose(t *testing.T) {
	if _, err := NewCompressedStream(nil, nil, CompressedStreamOptions{}); err == nil {
		t.Fatal("empty transport accepted")
	}
	if _, err := NewCompressedStream(strings.NewReader(""), nil,
		CompressedStreamOptions{Legacy: true, NextRead: &StreamBlockID{}}); err == nil {
		t.Fatal("legacy resume accepted")
	}
	output := &failFlushWriter{}
	writer, err := NewCompressedStream(nil, output, CompressedStreamOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := writer.Read(make([]byte, 1)); err == nil {
		t.Fatal("read without reader succeeded")
	}
	if _, err := writer.Write([]byte("data")); err != nil {
		t.Fatal(err)
	}
	if err := writer.Flush(); !errors.Is(err, errStreamTest) {
		t.Fatalf("flush error not preserved: %v", err)
	}
	if err := writer.Flush(); err == nil || !strings.Contains(err.Error(), "resume on a new stream") {
		t.Fatalf("failed transport reused: %v", err)
	}
	writer.Close()
	writer.Close()
	if _, err := writer.Write(nil); err == nil {
		t.Fatal("write after close succeeded")
	}
	if _, _, err := writer.LastWrittenBlock(); err == nil {
		t.Fatal("block query after close succeeded")
	}

	reader, err := NewCompressedStream(strings.NewReader("not a frame"), nil, CompressedStreamOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := reader.Write([]byte("x")); err == nil {
		t.Fatal("write without writer succeeded")
	}
	if _, err := io.ReadAll(reader); err == nil {
		t.Fatal("corrupt transport accepted")
	}
	reader.Close()
}

func TestCompressedStreamCallbackErrors(t *testing.T) {
	writer, err := NewCompressedStream(nil, failingWriter{}, CompressedStreamOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := writer.Write([]byte("data")); err != nil {
		t.Fatal(err)
	}
	if err := writer.Flush(); !errors.Is(err, errStreamTest) {
		t.Fatalf("write error not preserved: %v", err)
	}
	if err := writer.Flush(); err == nil || !strings.Contains(err.Error(), "resume on a new stream") {
		t.Fatalf("failed writer reused: %v", err)
	}
	writer.Close()
	writer, err = NewCompressedStream(nil, fullErrorWriter{}, CompressedStreamOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := writer.Write([]byte("data")); err != nil {
		t.Fatal(err)
	}
	if err := writer.Flush(); !errors.Is(err, errStreamTest) {
		t.Fatalf("full write error not preserved: %v", err)
	}
	if _, ok, err := writer.LastWrittenBlock(); ok || err != nil {
		t.Fatalf("failed block marked written: present=%v err=%v", ok, err)
	}
	if err := writer.Flush(); err == nil || !strings.Contains(err.Error(), "resume on a new stream") {
		t.Fatalf("failed full writer reused: %v", err)
	}
	writer.Close()
	reader, err := NewCompressedStream(failingReader{}, nil, CompressedStreamOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := reader.Read(make([]byte, 10)); !errors.Is(err, errStreamTest) {
		t.Fatalf("read error not preserved: %v", err)
	}
	reader.Close()
}

func TestCompressedStreamConcurrentWritesAndClose(t *testing.T) {
	var wire bytes.Buffer
	writer, err := NewCompressedStream(nil, &wire, CompressedStreamOptions{})
	if err != nil {
		t.Fatal(err)
	}
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for j := 0; j < 20; j++ {
				if n, err := writer.Write([]byte("abcd")); n != 4 || err != nil {
					t.Errorf("concurrent write: %d %v", n, err)
					return
				}
			}
		}()
	}
	wg.Wait()
	if err := writer.Flush(); err != nil {
		t.Fatal(err)
	}
	writer.Close()
	reader, err := NewCompressedStream(&wire, nil, CompressedStreamOptions{})
	if err != nil {
		t.Fatal(err)
	}
	result, err := io.ReadAll(reader)
	if err != nil || string(result) != strings.Repeat("abcd", 160) {
		t.Fatalf("concurrent result: length=%d error=%v", len(result), err)
	}
	reader.Close()

	var unflushed bytes.Buffer
	writer, err = NewCompressedStream(nil, &unflushed, CompressedStreamOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := writer.Write([]byte("discarded")); err != nil {
		t.Fatal(err)
	}
	writer.Close()
	if unflushed.Len() != 0 {
		t.Fatal("close unexpectedly flushed buffered data")
	}
}
