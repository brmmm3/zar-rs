#include "controls.h"
#include "czarlib.h"

extern int gozarlibProgress(uintptr_t handle, uint32_t kind, char *message, uint64_t value);
extern int gozarlibCancelled(uintptr_t handle);
extern int gozarlibConfirm(uintptr_t handle, char *prompt);

static int progress(void *context, uint32_t kind, const char *message, uint64_t value) {
    return gozarlibProgress(*(uintptr_t *)context, kind, (char *)message, value);
}
static int cancelled(void *context) {
    return gozarlibCancelled(*(uintptr_t *)context);
}
static int confirm(void *context, const char *prompt) {
    return gozarlibConfirm(*(uintptr_t *)context, (char *)prompt);
}

int gozarlib_execute_with_callbacks(const char *operation, const char *request,
    uintptr_t handle, int event, int cancel, int overwrite,
    char **response, char **error) {
    czarlib_progress_callbacks callbacks = {
        &handle, event ? progress : NULL, cancel ? cancelled : NULL, overwrite ? confirm : NULL
    };
    return czarlib_execute_json_with_callbacks(operation, request, &callbacks, response, error);
}

int gozarlib_reader_with_callbacks(const czarlib_stream *archive, const char *operation,
    const char *options, uintptr_t handle, int event, int cancel, int overwrite,
    char **response, char **error) {
    czarlib_progress_callbacks callbacks = {
        &handle, event ? progress : NULL, cancel ? cancelled : NULL, overwrite ? confirm : NULL
    };
    return czarlib_execute_reader_json_with_callbacks(
        archive, operation, options, &callbacks, response, error);
}
