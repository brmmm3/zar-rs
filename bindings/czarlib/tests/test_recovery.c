#include "czarlib.h"

#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define REQUIRE(condition)                                                      \
    do {                                                                        \
        if (!(condition)) {                                                     \
            fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #condition); \
            exit(1);                                                            \
        }                                                                       \
    } while (0)

typedef struct {
    int fd;
    int attempts;
    int releases;
    int fail_first;
} connector_context;

static int socket_read(void *context, unsigned char *buffer, size_t capacity, size_t *count) {
    connector_context *connection = context;
    ssize_t n = read(connection->fd, buffer, capacity > 19 ? 19 : capacity);
    if (n < 0) return CZARLIB_RECOVERY_ERROR;
    *count = (size_t)n;
    return CZARLIB_RECOVERY_OK;
}

static int socket_write(void *context, const unsigned char *buffer, size_t length, size_t *count) {
    connector_context *connection = context;
    ssize_t n = write(connection->fd, buffer, length > 23 ? 23 : length);
    if (n < 0) return CZARLIB_RECOVERY_ERROR;
    *count = (size_t)n;
    return CZARLIB_RECOVERY_OK;
}

static int socket_flush(void *context) {
    (void)context;
    return CZARLIB_RECOVERY_OK;
}

static void socket_release(void *context) {
    connector_context *connection = context;
    connection->releases++;
    close(connection->fd);
}

static int connect_stream(void *context, czarlib_recovery_connection *connection) {
    connector_context *connector = context;
    connector->attempts++;
    if (connector->fail_first && connector->attempts == 1) {
        return CZARLIB_RECOVERY_CONNECTION_REFUSED;
    }
    connection->stream = (czarlib_stream){connector, socket_read, socket_write, NULL};
    connection->flush = socket_flush;
    connection->release = socket_release;
    return CZARLIB_RECOVERY_OK;
}

static int file_read(void *context, unsigned char *buffer, size_t capacity, size_t *count) {
    FILE *file = context;
    *count = fread(buffer, 1, capacity, file);
    return ferror(file) != 0;
}

static int file_write(void *context, const unsigned char *buffer, size_t length, size_t *count) {
    FILE *file = context;
    *count = fwrite(buffer, 1, length, file);
    return ferror(file) != 0;
}

typedef struct {
    connector_context connector;
    FILE *output;
    int status;
    char *error;
} receiver_args;

static void *receive(void *context) {
    receiver_args *args = context;
    czarlib_stream destination = {args->output, NULL, file_write, NULL};
    args->status = czarlib_receive_recoverable_stream(
        &destination, &args->connector, connect_stream, 2, 0, &args->error);
    return NULL;
}

int main(void) {
    alarm(10);
    signal(SIGPIPE, SIG_IGN);
    int sockets[2];
    REQUIRE(socketpair(AF_UNIX, SOCK_STREAM, 0, sockets) == 0);
    FILE *source = tmpfile();
    FILE *destination = tmpfile();
    REQUIRE(source && destination);
    const char payload[] = "Recoverable C transport with short callbacks";
    REQUIRE(fwrite(payload, 1, sizeof(payload), source) == sizeof(payload));
    rewind(source);

    receiver_args args = {{sockets[1], 0, 0, 0}, destination, -1, NULL};
    pthread_t thread;
    REQUIRE(pthread_create(&thread, NULL, receive, &args) == 0);
    connector_context sender = {sockets[0], 0, 0, 1};
    czarlib_stream input = {source, file_read, NULL, NULL};
    char *error = NULL;
    int result = czarlib_send_recoverable_stream(&input, &sender, connect_stream, 2, 0, &error);
    REQUIRE(result == 0 && error == NULL);
    REQUIRE(pthread_join(thread, NULL) == 0);
    REQUIRE(args.status == 0 && args.error == NULL);
    REQUIRE(sender.attempts == 2 && sender.releases == 1);
    REQUIRE(args.connector.attempts == 1 && args.connector.releases == 1);
    rewind(destination);
    char actual[sizeof(payload)];
    REQUIRE(fread(actual, 1, sizeof(actual), destination) == sizeof(actual));
    REQUIRE(memcmp(payload, actual, sizeof(payload)) == 0);
    REQUIRE(fclose(source) == 0);
    REQUIRE(fclose(destination) == 0);
    return 0;
}
