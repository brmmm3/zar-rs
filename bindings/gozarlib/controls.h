#ifndef GOZARLIB_CONTROLS_H
#define GOZARLIB_CONTROLS_H
#include <stdint.h>
#include "czarlib.h"

int gozarlib_execute_with_callbacks(const char *operation, const char *request,
    uintptr_t handle, int event, int cancelled, int confirm,
    char **response, char **error);
int gozarlib_reader_with_callbacks(const czarlib_stream *archive, const char *operation,
    const char *options, uintptr_t handle, int event, int cancelled, int confirm,
    char **response, char **error);
#endif
