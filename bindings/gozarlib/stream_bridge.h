#include <stdint.h>
#include "czarlib.h"

czarlib_stream go_stream_new(uintptr_t handle, int readable, int writable, int seekable);
void go_stream_free(czarlib_stream *stream);
int go_compressed_stream_new(const czarlib_stream *stream, int legacy,
    const czarlib_stream_block_id *next_write, const czarlib_stream_block_id *next_read,
    czarlib_compressed_stream **result, char **error);
int go_send_recoverable_stream(const czarlib_stream *source, uintptr_t connector,
    size_t max_reconnects, uint64_t delay_ms, char **error);
int go_receive_recoverable_stream(const czarlib_stream *destination, uintptr_t connector,
    size_t max_reconnects, uint64_t delay_ms, char **error);
