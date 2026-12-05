package gozarlib

/*
#include <stdlib.h>
#include "controls.h"
#include "czarlib.h"
*/
import "C"

import (
	"encoding/json"
	"errors"
	"fmt"
	"runtime/cgo"
	"sync"
)

type ProgressEvent uint32

const (
	ProgressMessage ProgressEvent = iota
	ProgressAdvance
	ProgressTotal
	ProgressStartPhase
	ProgressResetPhase
	ProgressInputSummary
	ProgressExtractionSummary
	ProgressWarning
)

type OverwriteDecision int

const (
	OverwriteYes OverwriteDecision = iota
	OverwriteNo
	OverwriteAlways
	OverwriteNever
)

// ArchiveCallbacks may be called concurrently from native worker threads.
// Callbacks return an error to stop the operation. Panics are converted to errors.
type ArchiveCallbacks struct {
	OnProgress       func(ProgressEvent, string, uint64) error
	IsCancelled      func() (bool, error)
	ConfirmOverwrite func(string) (OverwriteDecision, error)
}

type progressState struct {
	callbacks ArchiveCallbacks
	mu        sync.Mutex
	err       error
}

func (s *progressState) fail(err error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.err == nil {
		s.err = err
	}
}

func (s *progressState) failure() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.err
}

func (s *progressState) capturePanic() {
	if value := recover(); value != nil {
		s.fail(fmt.Errorf("archive callback panicked: %v", value))
	}
}

//export gozarlibProgress
func gozarlibProgress(handle C.uintptr_t, kind C.uint32_t, message *C.char, value C.uint64_t) (result C.int) {
	state := cgo.Handle(handle).Value().(*progressState)
	result = 1
	defer state.capturePanic()
	if state.failure() != nil {
		return
	}
	if err := state.callbacks.OnProgress(ProgressEvent(kind), C.GoString(message), uint64(value)); err != nil {
		state.fail(err)
		return
	}
	return 0
}

//export gozarlibCancelled
func gozarlibCancelled(handle C.uintptr_t) (result C.int) {
	state := cgo.Handle(handle).Value().(*progressState)
	result = -1
	defer state.capturePanic()
	if state.failure() != nil {
		return
	}
	cancelled, err := state.callbacks.IsCancelled()
	if err != nil {
		state.fail(err)
		return
	}
	if cancelled {
		return 1
	}
	return 0
}

//export gozarlibConfirm
func gozarlibConfirm(handle C.uintptr_t, prompt *C.char) (result C.int) {
	state := cgo.Handle(handle).Value().(*progressState)
	result = -1
	defer state.capturePanic()
	if state.failure() != nil {
		return
	}
	decision, err := state.callbacks.ConfirmOverwrite(C.GoString(prompt))
	if err != nil {
		state.fail(err)
		return
	}
	if decision < OverwriteYes || decision > OverwriteNever {
		state.fail(errors.New("invalid overwrite decision"))
		return
	}
	return C.int(decision)
}

// ExecuteJSONWithCallbacks executes a progress-enabled operation. Callbacks are
// synchronous, may run concurrently, and are not retained after the call.
func ExecuteJSONWithCallbacks(operation string, requestJSON []byte, callbacks ArchiveCallbacks) (json.RawMessage, error) {
	return executeJSON(operation, requestJSON, &callbacks)
}

// ExecuteWithCallbacks serializes request as JSON before executing an operation.
func ExecuteWithCallbacks(operation string, request any, callbacks ArchiveCallbacks) (json.RawMessage, error) {
	encoded, err := json.Marshal(request)
	if err != nil {
		return nil, fmt.Errorf("encode %s request: %w", operation, err)
	}
	return ExecuteJSONWithCallbacks(operation, encoded, callbacks)
}

func executeWithCallbacks(operation, request *C.char, callbacks *ArchiveCallbacks, response, message **C.char) (C.int, error) {
	state := &progressState{callbacks: *callbacks}
	handle := cgo.NewHandle(state)
	defer handle.Delete()
	flag := func(enabled bool) C.int {
		if enabled {
			return 1
		}
		return 0
	}
	status := C.gozarlib_execute_with_callbacks(operation, request, C.uintptr_t(handle),
		flag(callbacks.OnProgress != nil), flag(callbacks.IsCancelled != nil),
		flag(callbacks.ConfirmOverwrite != nil), response, message)
	return status, state.failure()
}

func readerWithCallbacks(source C.czarlib_stream, operation, options *C.char,
	callbacks *ArchiveCallbacks, response, message **C.char) (C.int, error) {
	state := &progressState{callbacks: *callbacks}
	handle := cgo.NewHandle(state)
	defer handle.Delete()
	flag := func(enabled bool) C.int {
		if enabled {
			return 1
		}
		return 0
	}
	status := C.gozarlib_reader_with_callbacks(&source, operation, options, C.uintptr_t(handle),
		flag(callbacks.OnProgress != nil), flag(callbacks.IsCancelled != nil),
		flag(callbacks.ConfirmOverwrite != nil), response, message)
	return status, state.failure()
}
