#include <stdlib.h>
#include "stream_bridge.h"

extern int goStreamRead(uintptr_t, unsigned char *, size_t, size_t *);
extern int goStreamWrite(uintptr_t, unsigned char *, size_t, size_t *);
extern int goStreamSeek(uintptr_t, int32_t, int64_t, uint64_t *);
extern int goStreamFlush(uintptr_t);
extern int goRecoveryConnect(uintptr_t, uintptr_t *);
extern int goRecoveryRead(uintptr_t, unsigned char *, size_t, size_t *);
extern int goRecoveryWrite(uintptr_t, unsigned char *, size_t, size_t *);
extern int goRecoveryFlush(uintptr_t);
extern void goRecoveryRelease(uintptr_t);

static int stream_read(void *context, unsigned char *buf, size_t len, size_t *count) {
    return goStreamRead(*(uintptr_t *)context, buf, len, count);
}

static int stream_write(void *context, const unsigned char *buf, size_t len, size_t *count) {
    return goStreamWrite(*(uintptr_t *)context, (unsigned char *)buf, len, count);
}

static int stream_seek(void *context, int32_t origin, int64_t offset, uint64_t *position) {
    return goStreamSeek(*(uintptr_t *)context, origin, offset, position);
}

static int stream_flush(void *context) {
    return goStreamFlush(*(uintptr_t *)context);
}

int go_compressed_stream_new(const czarlib_stream *stream, int legacy,
    const czarlib_stream_block_id *next_write, const czarlib_stream_block_id *next_read,
    czarlib_compressed_stream **result, char **error) {
    return czarlib_compressed_stream_new(stream, stream->write ? stream_flush : NULL,
        legacy, next_write, next_read, result, error);
}

czarlib_stream go_stream_new(uintptr_t handle, int readable, int writable, int seekable) {
    czarlib_stream stream = {0};
    uintptr_t *context = malloc(sizeof(*context));
    if (!context) return stream;
    *context = handle;
    stream.context = context;
    stream.read = readable ? stream_read : NULL;
    stream.write = writable ? stream_write : NULL;
    stream.seek = seekable ? stream_seek : NULL;
    return stream;
}

void go_stream_free(czarlib_stream *stream) {
    free(stream->context);
    stream->context = NULL;
}

static int recovery_read(void *context, unsigned char *buf, size_t len, size_t *count) {
    return goRecoveryRead(*(uintptr_t *)context, buf, len, count);
}

static int recovery_write(void *context, const unsigned char *buf, size_t len, size_t *count) {
    return goRecoveryWrite(*(uintptr_t *)context, (unsigned char *)buf, len, count);
}

static int recovery_flush(void *context) {
    return goRecoveryFlush(*(uintptr_t *)context);
}

static void recovery_release(void *context) {
    uintptr_t *handle = context;
    goRecoveryRelease(*handle);
    free(handle);
}

static int recovery_connect(void *context, czarlib_recovery_connection *connection) {
    uintptr_t handle = 0;
    int status = goRecoveryConnect(*(uintptr_t *)context, &handle);
    if (status != CZARLIB_RECOVERY_OK) return status;
    connection->stream = go_stream_new(handle, 1, 1, 0);
    if (!connection->stream.context) {
        goRecoveryRelease(handle);
        return CZARLIB_RECOVERY_ERROR;
    }
    connection->stream.read = recovery_read;
    connection->stream.write = recovery_write;
    connection->flush = recovery_flush;
    connection->release = recovery_release;
    return CZARLIB_RECOVERY_OK;
}

int go_send_recoverable_stream(const czarlib_stream *source, uintptr_t connector,
    size_t max_reconnects, uint64_t delay_ms, char **error) {
    return czarlib_send_recoverable_stream(source, &connector, recovery_connect,
        max_reconnects, delay_ms, error);
}

int go_receive_recoverable_stream(const czarlib_stream *destination, uintptr_t connector,
    size_t max_reconnects, uint64_t delay_ms, char **error) {
    return czarlib_receive_recoverable_stream(destination, &connector, recovery_connect,
        max_reconnects, delay_ms, error);
}
