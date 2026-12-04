package gozarlib

/*
#include "stream_bridge.h"
*/
import "C"

import (
	"errors"
	"io"
	"sync"
	"unsafe"
)

// StreamBlockID identifies a block in one transport direction.
type StreamBlockID struct {
	StreamID   [16]byte
	BlockIndex uint32
}

// CompressedStreamOptions configures the legacy format or resume checkpoints.
// Resume checkpoints must be nil when Legacy is true.
type CompressedStreamOptions struct {
	Legacy    bool
	NextWrite *StreamBlockID
	NextRead  *StreamBlockID
}

// CompressedStream wraps a caller-owned transport. It must not be copied.
// Methods serialize concurrent calls; callbacks must not reenter the stream.
// Close releases native resources without flushing or closing the transport.
type CompressedStream struct {
	mu     sync.Mutex
	handle *C.czarlib_compressed_stream
	native *nativeStream
}

func nativeBlockID(id *StreamBlockID) *C.czarlib_stream_block_id {
	if id == nil {
		return nil
	}
	result := new(C.czarlib_stream_block_id)
	for i, b := range id.StreamID {
		result.stream_id[i] = C.uint8_t(b)
	}
	result.block_index = C.uint32_t(id.BlockIndex)
	return result
}

// NewCompressedStream wraps a reader and/or writer. If the writer implements
// Flush() error, Flush calls it after emitting pending blocks.
func NewCompressedStream(reader io.Reader, writer io.Writer, options CompressedStreamOptions) (*CompressedStream, error) {
	if reader == nil && writer == nil {
		return nil, errors.New("compressed stream requires a reader or writer")
	}
	if options.Legacy && (options.NextRead != nil || options.NextWrite != nil) {
		return nil, errors.New("legacy compressed streams cannot resume with block IDs")
	}
	native, err := newNativeStream(&streamState{reader: reader, writer: writer, strictWrite: true})
	if err != nil {
		return nil, err
	}
	legacy := C.int(0)
	if options.Legacy {
		legacy = 1
	}
	stream := &CompressedStream{native: native}
	var message *C.char
	status := C.go_compressed_stream_new(&native.value, legacy, nativeBlockID(options.NextWrite),
		nativeBlockID(options.NextRead), &stream.handle, &message)
	if err := streamResult(status, message, native); err != nil {
		native.close()
		return nil, err
	}
	return stream, nil
}

func (s *CompressedStream) prepare() error {
	if s.handle == nil {
		return errors.New("compressed stream is closed")
	}
	s.native.state.err = nil
	return nil
}

// Read implements io.Reader. A zero-byte read on a nonempty buffer returns io.EOF.
func (s *CompressedStream) Read(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if err := s.prepare(); err != nil {
		return 0, err
	}
	var count C.size_t
	var message *C.char
	status := C.czarlib_compressed_stream_read(s.handle, (*C.uchar)(unsafe.Pointer(unsafe.SliceData(p))),
		C.size_t(len(p)), &count, &message)
	err := streamResult(status, message, s.native)
	if err == nil && count == 0 && len(p) > 0 {
		err = io.EOF
	}
	return int(count), err
}

// Write implements io.Writer, buffering data until a block fills or Flush is called.
func (s *CompressedStream) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if err := s.prepare(); err != nil {
		return 0, err
	}
	total := 0
	for {
		var count C.size_t
		var message *C.char
		status := C.czarlib_compressed_stream_write(s.handle, (*C.uchar)(unsafe.Pointer(unsafe.SliceData(p[total:]))),
			C.size_t(len(p)-total), &count, &message)
		total += int(count)
		if err := streamResult(status, message, s.native); err != nil {
			return total, err
		}
		if total == len(p) {
			return total, nil
		}
		if count == 0 {
			return total, io.ErrNoProgress
		}
	}
}

// Flush emits pending blocks and flushes the underlying writer when supported.
func (s *CompressedStream) Flush() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if err := s.prepare(); err != nil {
		return err
	}
	var message *C.char
	status := C.czarlib_compressed_stream_flush(s.handle, &message)
	return streamResult(status, message, s.native)
}

func (s *CompressedStream) blockID(which C.int) (StreamBlockID, bool, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	var result StreamBlockID
	if err := s.prepare(); err != nil {
		return result, false, err
	}
	var id C.czarlib_stream_block_id
	var present C.int
	var message *C.char
	status := C.czarlib_compressed_stream_block_id(s.handle, which, &id, &present, &message)
	if err := streamResult(status, message, s.native); err != nil {
		return result, false, err
	}
	if present != 0 {
		for i, b := range id.stream_id {
			result.StreamID[i] = byte(b)
		}
		result.BlockIndex = uint32(id.block_index)
	}
	return result, present != 0, nil
}

// LastWrittenBlock returns the last block completely written to the transport.
func (s *CompressedStream) LastWrittenBlock() (StreamBlockID, bool, error) {
	return s.blockID(0)
}

// LastReadBlock returns the last block completely delivered to the caller.
func (s *CompressedStream) LastReadBlock() (StreamBlockID, bool, error) {
	return s.blockID(1)
}

// NextWriteBlock returns the next write checkpoint, if one has been assigned.
func (s *CompressedStream) NextWriteBlock() (StreamBlockID, bool, error) {
	return s.blockID(2)
}

// Close releases the wrapper without flushing or closing its transport.
func (s *CompressedStream) Close() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.handle != nil {
		C.czarlib_compressed_stream_free(s.handle)
		s.handle = nil
		s.native.close()
	}
	return nil
}
