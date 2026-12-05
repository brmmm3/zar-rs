#include <lua.h>
#include <lauxlib.h>
#include "czarlib.h"

#include <limits.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

_Static_assert(LUA_MAXINTEGER >= INT64_MAX, "Lua must use 64-bit integers");

typedef struct {
    lua_State *lua;
    int index;
    unsigned char *read_buffer;
    const unsigned char *write_buffer;
    size_t size;
    size_t count;
    uint64_t position;
    int32_t origin;
    int64_t offset;
    uint64_t written;
    const char *method;
    char error[512];
    int recovery_mode;
    int recovery_status;
} stream_context;

static const char *checked_string(lua_State *lua, int index, const char *name) {
    size_t length;
    luaL_checktype(lua, index, LUA_TSTRING);
    const char *value = luaL_checklstring(lua, index, &length);
    if (memchr(value, '\0', length))
        luaL_error(lua, "%s must not contain NUL", name);
    return value;
}

static int finish(lua_State *lua, int status, char *message) {
    if (status == 0) {
        czarlib_string_free(message);
        lua_pushboolean(lua, 1);
        return 1;
    }
    lua_pushnil(lua);
    if (message) {
        lua_pushstring(lua, message);
        czarlib_string_free(message);
    } else {
        lua_pushfstring(lua, "czarlib failed with status %d", status);
    }
    return 2;
}

typedef enum { CONTROL_EVENT, CONTROL_CANCEL, CONTROL_CONFIRM } control_kind;

typedef struct control_request {
    struct control_request *next;
    control_kind type;
    uint32_t kind;
    const char *message;
    uint64_t value;
    int result;
    int done;
} control_request;

typedef struct {
    pthread_mutex_t mutex;
    pthread_cond_t changed;
    control_request *head;
    control_request *tail;
    const char *operation;
    const char *request;
    czarlib_progress_callbacks callbacks;
    char *response;
    char *error;
    int status;
    int done;
} control_context;

static int control_submit(control_context *context, control_request *request) {
    pthread_mutex_lock(&context->mutex);
    if (context->tail != NULL) context->tail->next = request;
    else context->head = request;
    context->tail = request;
    pthread_cond_broadcast(&context->changed);
    while (!request->done) pthread_cond_wait(&context->changed, &context->mutex);
    int result = request->result;
    pthread_mutex_unlock(&context->mutex);
    return result;
}

static int control_event(void *context, uint32_t kind, const char *message, uint64_t value) {
    control_request request = { .type = CONTROL_EVENT, .kind = kind, .message = message, .value = value };
    return control_submit(context, &request);
}

static int control_cancel(void *context) {
    control_request request = { .type = CONTROL_CANCEL };
    return control_submit(context, &request);
}

static int control_confirm(void *context, const char *prompt) {
    control_request request = { .type = CONTROL_CONFIRM, .message = prompt };
    return control_submit(context, &request);
}

static void *control_worker(void *arg) {
    control_context *context = arg;
    context->status = czarlib_execute_json_with_callbacks(context->operation, context->request,
        &context->callbacks, &context->response, &context->error);
    pthread_mutex_lock(&context->mutex);
    context->done = 1;
    pthread_cond_broadcast(&context->changed);
    pthread_mutex_unlock(&context->mutex);
    return NULL;
}

/* Invoked under lua_pcall so allocation and callback errors cannot strand the worker. */
static int control_invoke(lua_State *lua) {
    control_request *request = lua_touserdata(lua, 1);
    const char *name = request->type == CONTROL_EVENT ? "on_progress" :
        request->type == CONTROL_CANCEL ? "is_cancelled" : "confirm_overwrite";
    lua_pushstring(lua, name);
    lua_rawget(lua, 2);
    if (!lua_isfunction(lua, -1)) return luaL_error(lua, "%s must remain a function", name);
    if (request->type == CONTROL_EVENT) {
        if (request->value > (uint64_t)LUA_MAXINTEGER)
            return luaL_error(lua, "progress value exceeds Lua integer range");
        lua_pushinteger(lua, request->kind);
        lua_pushstring(lua, request->message);
        lua_pushinteger(lua, (lua_Integer)request->value);
        lua_call(lua, 3, 0);
        lua_pushinteger(lua, 0);
    } else if (request->type == CONTROL_CANCEL) {
        lua_call(lua, 0, 1);
        if (!lua_isboolean(lua, -1)) return luaL_error(lua, "is_cancelled must return a boolean");
        int cancelled = lua_toboolean(lua, -1);
        lua_pushinteger(lua, cancelled);
    } else {
        lua_pushstring(lua, request->message);
        lua_call(lua, 1, 1);
        size_t length = 0;
        const char *decision = lua_type(lua, -1) == LUA_TSTRING ? lua_tolstring(lua, -1, &length) : NULL;
        if (decision == NULL || strlen(decision) != length)
            return luaL_error(lua, "confirm_overwrite must return a decision string");
        int value;
        if (strcmp(decision, "yes") == 0) value = CZARLIB_OVERWRITE_YES;
        else if (strcmp(decision, "no") == 0) value = CZARLIB_OVERWRITE_NO;
        else if (strcmp(decision, "always") == 0) value = CZARLIB_OVERWRITE_ALWAYS;
        else if (strcmp(decision, "never") == 0) value = CZARLIB_OVERWRITE_NEVER;
        else return luaL_error(lua, "invalid overwrite decision");
        lua_pushinteger(lua, value);
    }
    return 1;
}

static int control_field(lua_State *lua, int table, const char *name) {
    lua_pushstring(lua, name);
    lua_rawget(lua, table);
    int present = !lua_isnil(lua, -1);
    if (present && !lua_isfunction(lua, -1)) luaL_error(lua, "%s must be a function", name);
    lua_pop(lua, 1);
    return present;
}

static int execute_json(lua_State *lua) {
    const char *operation = checked_string(lua, 1, "operation");
    const char *request = checked_string(lua, 2, "request");
    char *response = NULL;
    char *error = NULL;
    int status;
    if (lua_isnoneornil(lua, 3)) {
        status = czarlib_execute_json(operation, request, &response, &error);
    } else {
        luaL_checktype(lua, 3, LUA_TTABLE);
        int progress = control_field(lua, 3, "on_progress");
        int cancellation = control_field(lua, 3, "is_cancelled");
        int overwrite = control_field(lua, 3, "confirm_overwrite");
        if (!progress && !cancellation && !overwrite) {
            status = czarlib_execute_json(operation, request, &response, &error);
        } else {
            if (!lua_checkstack(lua, 8))
                return luaL_error(lua, "cannot reserve callback stack");
            lua_pushcfunction(lua, control_invoke);
            int invoke = lua_absindex(lua, -1);
            lua_pushliteral(lua, "archive callback failed with a nil error");
            int nil_error = lua_absindex(lua, -1);
            control_context context = {.operation = operation, .request = request};
            context.callbacks = (czarlib_progress_callbacks){
                &context, progress ? control_event : NULL, cancellation ? control_cancel : NULL,
                overwrite ? control_confirm : NULL};
            if (pthread_mutex_init(&context.mutex, NULL) != 0)
                return luaL_error(lua, "cannot initialize callback mutex");
            if (pthread_cond_init(&context.changed, NULL) != 0) {
                pthread_mutex_destroy(&context.mutex);
                return luaL_error(lua, "cannot initialize callback condition");
            }
            pthread_t worker;
            if (pthread_create(&worker, NULL, control_worker, &context) != 0) {
                pthread_cond_destroy(&context.changed);
                pthread_mutex_destroy(&context.mutex);
                return luaL_error(lua, "cannot start archive worker");
            }
            int callback_error = 0;
            pthread_mutex_lock(&context.mutex);
            for (;;) {
                while (context.head == NULL && !context.done)
                    pthread_cond_wait(&context.changed, &context.mutex);
                if (context.head == NULL && context.done)
                    break;
                control_request *current = context.head;
                context.head = current->next;
                if (context.head == NULL)
                    context.tail = NULL;
                pthread_mutex_unlock(&context.mutex);
                int result = -1;
                if (!callback_error) {
                    lua_pushvalue(lua, invoke);
                    lua_pushlightuserdata(lua, current);
                    lua_pushvalue(lua, 3);
                    if (lua_pcall(lua, 2, 1, 0) == LUA_OK) {
                        result = (int)lua_tointeger(lua, -1);
                        lua_pop(lua, 1);
                    } else {
                        if (lua_isnil(lua, -1)) {
                            lua_pop(lua, 1);
                            lua_pushvalue(lua, nil_error);
                        }
                        callback_error = lua_absindex(lua, -1);
                    }
                }
                pthread_mutex_lock(&context.mutex);
                current->result = result;
                current->done = 1;
                pthread_cond_broadcast(&context.changed);
            }
            pthread_mutex_unlock(&context.mutex);
            pthread_join(worker, NULL);
            pthread_cond_destroy(&context.changed);
            pthread_mutex_destroy(&context.mutex);
            response = context.response;
            error = context.error;
            status = context.status;
            if (callback_error) {
                czarlib_string_free(response);
                czarlib_string_free(error);
                lua_pushnil(lua);
                lua_pushvalue(lua, callback_error);
                return 2;
            }
        }
    }
    if (status != 0 || !response) {
        czarlib_string_free(response);
        return finish(lua, status == 0 ? 2 : status, error);
    }
    czarlib_string_free(error);
    lua_pushstring(lua, response);
    czarlib_string_free(response);
    return 1;
}

static const char *anchored_string(lua_State *lua, int table, lua_Integer index,
        int anchors, lua_Integer anchor, const char *name) {
    lua_rawgeti(lua, table, index);
    const char *value = checked_string(lua, -1, name);
    lua_pushvalue(lua, -1);
    lua_rawseti(lua, anchors, anchor);
    lua_pop(lua, 1);
    return value;
}

static int rename_archive_entries(lua_State *lua) {
    const char *archive = checked_string(lua, 1, "archive");
    luaL_checktype(lua, 2, LUA_TTABLE);
    luaL_checktype(lua, 3, LUA_TTABLE);
    luaL_checktype(lua, 6, LUA_TTABLE);
    luaL_checktype(lua, 7, LUA_TTABLE);
    const char *base = lua_isnoneornil(lua, 4) ? NULL : checked_string(lua, 4, "base");
    const char *aead = lua_isnoneornil(lua, 8) ? NULL : checked_string(lua, 8, "aead");
    const char *scope = lua_isnoneornil(lua, 9) ? NULL : checked_string(lua, 9, "encryption scope");
    czarlib_bytes default_password;
    czarlib_bytes *default_ptr = NULL;
    if (!lua_isnoneornil(lua, 5)) {
        luaL_checktype(lua, 5, LUA_TSTRING);
        default_password.data = (const unsigned char *)lua_tolstring(lua, 5, &default_password.length);
        default_ptr = &default_password;
    }
    lua_Integer count = luaL_len(lua, 2);
    lua_Integer password_count = luaL_len(lua, 6);
    if (count < 0 || count != luaL_len(lua, 3) ||
        (uint64_t)count > SIZE_MAX / sizeof(czarlib_archive_rename) ||
        password_count < 0 || password_count != luaL_len(lua, 7) ||
        (uint64_t)password_count > SIZE_MAX / sizeof(czarlib_commit_password))
        return luaL_error(lua, "invalid rename or password array length");
    lua_newtable(lua);
    int anchors = lua_absindex(lua, -1);
    czarlib_archive_rename *renames = count == 0 ? NULL :
        lua_newuserdatauv(lua, (size_t)count * sizeof(*renames), 0);
    czarlib_commit_password *passwords = password_count == 0 ? NULL :
        lua_newuserdatauv(lua, (size_t)password_count * sizeof(*passwords), 0);
    for (lua_Integer i = 0; i < count; i++) {
        renames[i].from = anchored_string(lua, 2, i + 1, anchors, i * 2 + 1, "from");
        renames[i].to = anchored_string(lua, 3, i + 1, anchors, i * 2 + 2, "to");
    }
    for (lua_Integer i = 0; i < password_count; i++) {
        passwords[i].commit = anchored_string(lua, 6, i + 1, anchors, count * 2 + i * 2 + 1, "commit");
        lua_rawgeti(lua, 7, i + 1);
        luaL_checktype(lua, -1, LUA_TSTRING);
        passwords[i].password.data = (const unsigned char *)lua_tolstring(
            lua, -1, &passwords[i].password.length);
        lua_pushvalue(lua, -1);
        lua_rawseti(lua, anchors, count * 2 + i * 2 + 2);
        lua_pop(lua, 1);
    }
    char *message = NULL;
    int status = czarlib_rename_archive_entries(archive, renames, (size_t)count, base,
        default_ptr, passwords, (size_t)password_count, aead, scope, &message);
    return finish(lua, status, message);
}

static int recovery_kind(lua_State *lua, int index) {
    if (lua_isnil(lua, index)) return CZARLIB_RECOVERY_ERROR;
    if (lua_type(lua, index) != LUA_TSTRING)
        return luaL_error(lua, "recovery error kind must be a string");
    size_t length;
    const char *kind = lua_tolstring(lua, index, &length);
    if (memchr(kind, '\0', length))
        return luaL_error(lua, "unknown recovery error kind");
    if (strcmp(kind, "unexpected-eof") == 0) return CZARLIB_RECOVERY_UNEXPECTED_EOF;
    if (strcmp(kind, "broken-pipe") == 0) return CZARLIB_RECOVERY_BROKEN_PIPE;
    if (strcmp(kind, "connection-aborted") == 0) return CZARLIB_RECOVERY_CONNECTION_ABORTED;
    if (strcmp(kind, "connection-reset") == 0) return CZARLIB_RECOVERY_CONNECTION_RESET;
    if (strcmp(kind, "connection-refused") == 0) return CZARLIB_RECOVERY_CONNECTION_REFUSED;
    if (strcmp(kind, "not-connected") == 0) return CZARLIB_RECOVERY_NOT_CONNECTED;
    if (strcmp(kind, "timed-out") == 0) return CZARLIB_RECOVERY_TIMED_OUT;
    if (strcmp(kind, "would-block") == 0) return CZARLIB_RECOVERY_WOULD_BLOCK;
    return luaL_error(lua, "unknown recovery error kind");
}

/* All Lua calls made by a stream callback are protected by lua_pcall. */
static int callback_call(lua_State *lua) {
    stream_context *ctx = lua_touserdata(lua, 2);
    const char *method = ctx->method;
    lua_getfield(lua, 1, method);
    if (!lua_isfunction(lua, -1))
        return luaL_error(lua, "stream has no %s method", method);
    lua_pushvalue(lua, 1);
    const int results = ctx->recovery_mode ? 3 : 2;
    const int value_index = -results;
    const int error_index = value_index + 1;
    if (strcmp(method, "read") == 0) {
        lua_pushinteger(lua, (lua_Integer)ctx->size);
        lua_call(lua, 2, results);
        if (!lua_isnil(lua, error_index)) {
            if (ctx->recovery_mode) ctx->recovery_status = recovery_kind(lua, -1);
            const char *error = lua_tostring(lua, error_index);
            return luaL_error(lua, "read: %s", error ? error : "failed");
        }
        if (ctx->recovery_mode && !lua_isnil(lua, -1))
            return luaL_error(lua, "recovery error kind requires an error");
        if (lua_isnil(lua, value_index)) {
            ctx->count = 0;
        } else {
            size_t length;
            if (lua_type(lua, value_index) != LUA_TSTRING)
                return luaL_error(lua, "read must return a string or nil");
            const char *data = lua_tolstring(lua, value_index, &length);
            if (length > ctx->size)
                return luaL_error(lua, "read returned too many bytes");
            memcpy(ctx->read_buffer, data, length);
            ctx->count = length;
        }
    } else if (strcmp(method, "write") == 0) {
        if (ctx->size > (uint64_t)LUA_MAXINTEGER ||
            ctx->written > (uint64_t)LUA_MAXINTEGER - ctx->size)
            return luaL_error(lua, "written byte count exceeds Lua integer range");
        lua_pushlstring(lua, (const char *)ctx->write_buffer, ctx->size);
        lua_call(lua, 2, results);
        if (!lua_isnil(lua, error_index) || lua_isnil(lua, value_index) ||
            (lua_isboolean(lua, value_index) && !lua_toboolean(lua, value_index))) {
            if (ctx->recovery_mode) ctx->recovery_status = recovery_kind(lua, -1);
            const char *error = lua_tostring(lua, error_index);
            return luaL_error(lua, "write: %s", error ? error : "failed");
        }
        if (ctx->recovery_mode && !lua_isnil(lua, -1))
            return luaL_error(lua, "recovery error kind requires an error");
        if (lua_isinteger(lua, value_index)) {
            lua_Integer count = lua_tointeger(lua, value_index);
            if (count < 0 || (uint64_t)count > ctx->size)
                return luaL_error(lua, "write returned an invalid byte count");
            ctx->count = (size_t)count;
        } else if (lua_isboolean(lua, value_index) || lua_istable(lua, value_index) || lua_isuserdata(lua, value_index)) {
            ctx->count = ctx->size;
        } else {
            return luaL_error(lua, "write must return a byte count or success value");
        }
        ctx->written += ctx->count;
    } else if (strcmp(method, "flush") == 0 || strcmp(method, "close") == 0) {
        lua_call(lua, 1, results);
        if (!lua_isnil(lua, error_index) || lua_isnil(lua, value_index) ||
            (lua_isboolean(lua, value_index) && !lua_toboolean(lua, value_index))) {
            if (ctx->recovery_mode) ctx->recovery_status = recovery_kind(lua, -1);
            const char *error = lua_tostring(lua, error_index);
            return luaL_error(lua, "%s: %s", method, error ? error : "failed");
        }
        if (ctx->recovery_mode && !lua_isnil(lua, -1))
            return luaL_error(lua, "recovery error kind requires an error");
    } else {
        static const char *origins[] = {"set", "cur", "end"};
        if (ctx->origin < 0 || ctx->origin > 2)
            return luaL_error(lua, "invalid seek origin");
        lua_pushstring(lua, origins[ctx->origin]);
        lua_pushinteger(lua, (lua_Integer)ctx->offset);
        lua_call(lua, 3, 2);
        if (!lua_isinteger(lua, -2) || lua_tointeger(lua, -2) < 0) {
            const char *error = lua_tostring(lua, -1);
            return luaL_error(lua, "seek: %s", error ? error : "invalid position");
        }
        ctx->position = (uint64_t)lua_tointeger(lua, -2);
    }
    return 0;
}

static int callback(stream_context *ctx, const char *method) {
    lua_State *lua = ctx->lua;
    ctx->method = method;
    ctx->recovery_status = CZARLIB_RECOVERY_ERROR;
    lua_pushcfunction(lua, callback_call);
    lua_pushvalue(lua, ctx->index);
    lua_pushlightuserdata(lua, ctx);
    if (lua_pcall(lua, 2, 0, 0) != LUA_OK) {
        const char *error = lua_type(lua, -1) == LUA_TSTRING ? lua_tostring(lua, -1) : NULL;
        snprintf(ctx->error, sizeof(ctx->error), "%s", error ? error : "stream callback failed");
        lua_pop(lua, 1);
        return 1;
    }
    return 0;
}

static int stream_read(void *context, unsigned char *buffer, size_t capacity, size_t *count) {
    stream_context *ctx = context;
    ctx->read_buffer = buffer;
    ctx->size = capacity > (size_t)LUA_MAXINTEGER ? (size_t)LUA_MAXINTEGER : capacity;
    ctx->count = 0;
    int status = callback(ctx, "read");
    *count = ctx->count;
    return status;
}

static int stream_write(void *context, const unsigned char *buffer, size_t length, size_t *count) {
    stream_context *ctx = context;
    ctx->write_buffer = buffer;
    ctx->size = length;
    ctx->count = 0;
    int status = callback(ctx, "write");
    *count = ctx->count;
    return status;
}

static int stream_seek(void *context, int32_t origin, int64_t offset, uint64_t *position) {
    stream_context *ctx = context;
    ctx->origin = origin;
    ctx->offset = offset;
    int status = callback(ctx, "seek");
    *position = ctx->position;
    return status;
}

static int stream_flush(void *context) {
    return callback(context, "flush");
}

static czarlib_stream stream(stream_context *ctx, lua_State *lua, int index,
                             int read, int write, int seek) {
    memset(ctx, 0, sizeof(*ctx));
    ctx->lua = lua;
    ctx->index = lua_absindex(lua, index);
    return (czarlib_stream){ctx, read ? stream_read : NULL,
                            write ? stream_write : NULL, seek ? stream_seek : NULL};
}

static int stream_finish(lua_State *lua, int status, char *message,
                         stream_context *contexts, size_t count, uint64_t written,
                         int return_count) {
    if (status == 0 && return_count) {
        czarlib_string_free(message);
        if (written > (uint64_t)LUA_MAXINTEGER)
            return luaL_error(lua, "written byte count exceeds Lua integer range");
        lua_pushinteger(lua, (lua_Integer)written);
        return 1;
    }
    if (status != 0) {
        for (size_t i = 0; i < count; i++) {
            if (contexts[i].error[0]) {
                czarlib_string_free(message);
                lua_pushnil(lua);
                lua_pushstring(lua, contexts[i].error);
                if (return_count) {
                    lua_pushinteger(lua, (lua_Integer)contexts[count - 1].written);
                    return 3;
                }
                return 2;
            }
        }
        if (return_count) {
            finish(lua, status, message);
            lua_pushinteger(lua, (lua_Integer)contexts[count - 1].written);
            return 3;
        }
    }
    return finish(lua, status, message);
}

static int create_from_readers(lua_State *lua) {
    luaL_checktype(lua, 2, LUA_TTABLE);
    const char *options = checked_string(lua, 3, "options");
    size_t count = lua_rawlen(lua, 2);
    if (count > (size_t)(INT_MAX - 16) / 3 ||
        count > (SIZE_MAX / sizeof(czarlib_stream_input)) ||
        count + 1 > (SIZE_MAX / sizeof(stream_context)))
        return luaL_error(lua, "too many inputs");
    luaL_checkstack(lua, (int)(3 * count + 16), "too many inputs");
    stream_context *contexts = lua_newuserdatauv(lua, (count + 1) * sizeof(*contexts), 0);
    czarlib_stream_input *inputs = lua_newuserdatauv(lua, count * sizeof(*inputs), 0);
    czarlib_stream archive = stream(&contexts[0], lua, 1, 0, 1, 1);
    for (size_t i = 0; i < count; i++) {
        lua_rawgeti(lua, 2, (lua_Integer)i + 1);
        luaL_checktype(lua, -1, LUA_TTABLE);
        lua_getfield(lua, -1, "path");
        inputs[i].path = checked_string(lua, -1, "input path");
        lua_getfield(lua, -2, "reader");
        if (!lua_istable(lua, -1) && !lua_isuserdata(lua, -1))
            return luaL_error(lua, "input reader must be a stream");
        inputs[i].stream = stream(&contexts[i + 1], lua, -1, 1, 0, 0);
    }
    char *error = NULL;
    int status = czarlib_create_archive_from_readers(&archive, inputs, count, options, &error);
    return stream_finish(lua, status, error, contexts, count + 1, 0, 0);
}

static int extract_to_writer(lua_State *lua) {
    const char *path = checked_string(lua, 2, "path");
    const char *options = checked_string(lua, 4, "options");
    luaL_checkstack(lua, 16, "stream callback");
    stream_context contexts[2];
    czarlib_stream archive = stream(&contexts[0], lua, 1, 1, 0, 1);
    czarlib_stream output = stream(&contexts[1], lua, 3, 0, 1, 0);
    uint64_t written = 0;
    char *error = NULL;
    int status = czarlib_extract_single_file_to_writer(
        &archive, path, &output, options, &written, &error);
    return stream_finish(lua, status, error, contexts, 2, written, 1);
}

typedef struct {
    lua_State *lua;
    int invoke;
    int callbacks;
    int nil_error;
    int error;
} direct_control_context;

static int direct_control_call(direct_control_context *context, control_request *request) {
    if (context->error) return -1;
    lua_State *lua = context->lua;
    lua_pushvalue(lua, context->invoke);
    lua_pushlightuserdata(lua, request);
    lua_pushvalue(lua, context->callbacks);
    if (lua_pcall(lua, 2, 1, 0) != LUA_OK) {
        if (lua_isnil(lua, -1)) {
            lua_pop(lua, 1);
            lua_pushvalue(lua, context->nil_error);
        }
        context->error = lua_absindex(lua, -1);
        return -1;
    }
    int result = (int)lua_tointeger(lua, -1);
    lua_pop(lua, 1);
    return result;
}

static int direct_control_event(void *context, uint32_t kind, const char *message, uint64_t value) {
    control_request request = { .type = CONTROL_EVENT, .kind = kind, .message = message, .value = value };
    return direct_control_call(context, &request);
}

static int direct_control_cancel(void *context) {
    control_request request = { .type = CONTROL_CANCEL };
    return direct_control_call(context, &request);
}

static int execute_reader_json(lua_State *lua) {
    const char *operation = checked_string(lua, 2, "operation");
    const char *options = checked_string(lua, 3, "options");
    luaL_checkstack(lua, 16, "stream callback");
    stream_context context;
    czarlib_stream archive = stream(&context, lua, 1, 1, 0, 1);
    char *response = NULL;
    char *error = NULL;
    int status;
    direct_control_context controls = { .lua = lua };
    if (lua_isnoneornil(lua, 4)) {
        status = czarlib_execute_reader_json(&archive, operation, options, &response, &error);
    } else {
        luaL_checktype(lua, 4, LUA_TTABLE);
        int progress = control_field(lua, 4, "on_progress");
        int cancellation = control_field(lua, 4, "is_cancelled");
        if (control_field(lua, 4, "confirm_overwrite"))
            return luaL_error(lua, "overwrite callbacks are not supported for bounded readers");
        lua_pushcfunction(lua, control_invoke);
        controls.invoke = lua_absindex(lua, -1);
        lua_pushliteral(lua, "archive callback failed with a nil error");
        controls.nil_error = lua_absindex(lua, -1);
        controls.callbacks = 4;
        czarlib_progress_callbacks callbacks = {
            &controls, progress ? direct_control_event : NULL,
            cancellation ? direct_control_cancel : NULL, NULL
        };
        status = czarlib_execute_reader_json_with_callbacks(
            &archive, operation, options, &callbacks, &response, &error);
        if (controls.error) {
            czarlib_string_free(response);
            czarlib_string_free(error);
            lua_pushnil(lua);
            lua_pushvalue(lua, controls.error);
            return 2;
        }
    }
    if (status != 0 || !response) {
        czarlib_string_free(response);
        return stream_finish(lua, status == 0 ? 2 : status, error, &context, 1, 0, 0);
    }
    czarlib_string_free(error);
    lua_pushstring(lua, response);
    czarlib_string_free(response);
    return 1;
}

typedef struct recovery_context recovery_context;

typedef struct {
    stream_context stream;
    recovery_context *owner;
} recovery_connection;

struct recovery_context {
    lua_State *lua;
    int connector_index;
    int cleanup_index;
    int connect_status;
    int cleanup_recording_failed;
    char last_error[512];
    recovery_connection connection;
};

static int recovery_connect_call(lua_State *lua) {
    recovery_context *ctx = lua_touserdata(lua, 2);
    lua_pushvalue(lua, 1);
    lua_call(lua, 0, 3);
    if (lua_isnil(lua, -3)) {
        ctx->connect_status = recovery_kind(lua, -1);
        const char *error = lua_tostring(lua, -2);
        return luaL_error(lua, "connect: %s", error ? error : "failed");
    }
    if (!lua_isnil(lua, -2) || !lua_isnil(lua, -1))
        return luaL_error(lua, "connector must return a stream or nil, error, kind");
    if (!lua_istable(lua, -3) && !lua_isuserdata(lua, -3))
        return luaL_error(lua, "connector must return a stream");
    lua_pushvalue(lua, -3);
    return 1;
}

static int recovery_read(void *opaque, unsigned char *buffer, size_t capacity, size_t *count) {
    recovery_connection *connection = opaque;
    int status = stream_read(&connection->stream, buffer, capacity, count);
    if (!status) return CZARLIB_RECOVERY_OK;
    snprintf(connection->owner->last_error, sizeof(connection->owner->last_error),
             "%s", connection->stream.error);
    return connection->stream.recovery_status;
}

static int recovery_write(void *opaque, const unsigned char *buffer, size_t length, size_t *count) {
    recovery_connection *connection = opaque;
    int status = stream_write(&connection->stream, buffer, length, count);
    if (!status) return CZARLIB_RECOVERY_OK;
    snprintf(connection->owner->last_error, sizeof(connection->owner->last_error),
             "%s", connection->stream.error);
    return connection->stream.recovery_status;
}

static int recovery_flush(void *opaque) {
    recovery_connection *connection = opaque;
    int status = stream_flush(&connection->stream);
    if (!status) return CZARLIB_RECOVERY_OK;
    snprintf(connection->owner->last_error, sizeof(connection->owner->last_error),
             "%s", connection->stream.error);
    return connection->stream.recovery_status;
}

static int recovery_append_cleanup(lua_State *lua) {
    const stream_context *ctx = lua_touserdata(lua, 2);
    lua_pushstring(lua, ctx->error);
    lua_rawseti(lua, 1, (lua_Integer)lua_rawlen(lua, 1) + 1);
    return 0;
}

static void recovery_release(void *opaque) {
    recovery_connection *connection = opaque;
    recovery_context *ctx = connection->owner;
    lua_State *lua = ctx->lua;
    if (callback(&connection->stream, "close")) {
        lua_pushcfunction(lua, recovery_append_cleanup);
        lua_pushvalue(lua, ctx->cleanup_index);
        lua_pushlightuserdata(lua, &connection->stream);
        if (lua_pcall(lua, 2, 0, 0) != LUA_OK) {
            ctx->cleanup_recording_failed = 1;
            lua_pop(lua, 1);
        }
    }
    lua_settop(lua, connection->stream.index - 1);
}

static int recovery_connect(void *opaque, czarlib_recovery_connection *out) {
    recovery_context *ctx = opaque;
    lua_State *lua = ctx->lua;
    ctx->connect_status = CZARLIB_RECOVERY_ERROR;
    lua_pushcfunction(lua, recovery_connect_call);
    lua_pushvalue(lua, ctx->connector_index);
    lua_pushlightuserdata(lua, ctx);
    if (lua_pcall(lua, 2, 1, 0) != LUA_OK) {
        const char *error = lua_type(lua, -1) == LUA_TSTRING ? lua_tostring(lua, -1) : NULL;
        snprintf(ctx->last_error, sizeof(ctx->last_error), "%s", error ? error : "connector failed");
        lua_pop(lua, 1);
        return ctx->connect_status;
    }
    ctx->last_error[0] = '\0';
    recovery_connection *connection = &ctx->connection;
    stream(&connection->stream, lua, -1, 1, 1, 0);
    connection->stream.recovery_mode = 1;
    connection->owner = ctx;
    out->stream = (czarlib_stream){connection, recovery_read, recovery_write, NULL};
    out->flush = recovery_flush;
    out->release = recovery_release;
    return CZARLIB_RECOVERY_OK;
}

static int recoverable_transfer(lua_State *lua, int sending) {
    luaL_argcheck(lua, lua_istable(lua, 1) || lua_isuserdata(lua, 1), 1, "stream expected");
    luaL_checktype(lua, 2, LUA_TFUNCTION);
    lua_Integer reconnects = luaL_checkinteger(lua, 3);
    lua_Integer delay = luaL_checkinteger(lua, 4);
    luaL_argcheck(lua, reconnects >= 0 && (uint64_t)reconnects <= SIZE_MAX, 3, "invalid reconnect limit");
    luaL_argcheck(lua, delay >= 0, 4, "invalid reconnect delay");
    luaL_checkstack(lua, 32, "recovery callbacks");
    lua_newtable(lua);
    recovery_context ctx = {0};
    ctx.lua = lua;
    ctx.connector_index = lua_absindex(lua, 2);
    ctx.cleanup_index = lua_absindex(lua, -1);
    stream_context endpoint;
    czarlib_stream native = stream(&endpoint, lua, 1, sending, !sending, 0);
    char *message = NULL;
    int status = sending
        ? czarlib_send_recoverable_stream(&native, &ctx, recovery_connect, (size_t)reconnects,
                                          (uint64_t)delay, &message)
        : czarlib_receive_recoverable_stream(&native, &ctx, recovery_connect, (size_t)reconnects,
                                             (uint64_t)delay, &message);
    if (ctx.cleanup_recording_failed) {
        lua_pushliteral(lua, "additional cleanup errors could not be recorded");
        lua_rawseti(lua, ctx.cleanup_index, (lua_Integer)lua_rawlen(lua, ctx.cleanup_index) + 1);
    }
    if (status == 0 && lua_rawlen(lua, ctx.cleanup_index) == 0)
        return finish(lua, status, message);
    lua_pushnil(lua);
    if (status == 0) {
        lua_pushliteral(lua, "recovery connection cleanup failed");
    } else if (endpoint.error[0]) {
        lua_pushstring(lua, endpoint.error);
    } else if (ctx.last_error[0]) {
        lua_pushstring(lua, ctx.last_error);
    } else if (message) {
        lua_pushstring(lua, message);
    } else {
        lua_pushfstring(lua, "czarlib failed with status %d", status);
    }
    czarlib_string_free(message);
    if (lua_rawlen(lua, ctx.cleanup_index) != 0) {
        lua_pushvalue(lua, ctx.cleanup_index);
        return 3;
    }
    return 2;
}

static int send_recoverable(lua_State *lua) { return recoverable_transfer(lua, 1); }
static int receive_recoverable(lua_State *lua) { return recoverable_transfer(lua, 0); }

#define COMPRESSED_STREAM_METATABLE "luazarlib.compressed_stream"
#define MAX_COMPRESSED_READ (1024 * 1024)

typedef struct {
    stream_context context;
    czarlib_compressed_stream *handle;
    int busy;
} compressed_stream;

static int read_block_id(lua_State *lua, int options, const char *field,
                         czarlib_stream_block_id *id) {
    lua_getfield(lua, options, field);
    if (lua_isnil(lua, -1)) {
        lua_pop(lua, 1);
        return 0;
    }
    luaL_checktype(lua, -1, LUA_TTABLE);
    lua_getfield(lua, -1, "stream_id");
    size_t length;
    luaL_checktype(lua, -1, LUA_TSTRING);
    const char *bytes = lua_tolstring(lua, -1, &length);
    if (length != sizeof(id->stream_id))
        luaL_error(lua, "%s.stream_id must contain 16 bytes", field);
    memcpy(id->stream_id, bytes, sizeof(id->stream_id));
    lua_pop(lua, 1);
    lua_getfield(lua, -1, "block_index");
    lua_Integer index = luaL_checkinteger(lua, -1);
    if (index < 0 || (uint64_t)index > UINT32_MAX)
        luaL_error(lua, "%s.block_index must be between 0 and 4294967295", field);
    id->block_index = (uint32_t)index;
    lua_pop(lua, 2);
    return 1;
}

static void push_block_id(lua_State *lua, const czarlib_stream_block_id *id) {
    lua_createtable(lua, 0, 2);
    lua_pushlstring(lua, (const char *)id->stream_id, sizeof(id->stream_id));
    lua_setfield(lua, -2, "stream_id");
    lua_pushinteger(lua, (lua_Integer)id->block_index);
    lua_setfield(lua, -2, "block_index");
}

static int compressed_new(lua_State *lua) {
    luaL_argcheck(lua, lua_istable(lua, 1) || lua_isuserdata(lua, 1), 1, "stream expected");
    size_t mode_length;
    const char *mode = luaL_optlstring(lua, 2, "rw", &mode_length);
    int readable = (mode_length == 1 && memcmp(mode, "r", 1) == 0) ||
                   (mode_length == 2 && memcmp(mode, "rw", 2) == 0);
    int writable = (mode_length == 1 && memcmp(mode, "w", 1) == 0) ||
                   (mode_length == 2 && memcmp(mode, "rw", 2) == 0);
    luaL_argcheck(lua, readable || writable, 2, "mode must be r, w, or rw");
    int legacy = 0, has_write = 0, has_read = 0;
    czarlib_stream_block_id next_write, next_read;
    if (!lua_isnoneornil(lua, 3)) {
        luaL_checktype(lua, 3, LUA_TTABLE);
        lua_getfield(lua, 3, "legacy");
        if (!lua_isnil(lua, -1)) luaL_checktype(lua, -1, LUA_TBOOLEAN);
        legacy = lua_toboolean(lua, -1);
        lua_pop(lua, 1);
        has_write = read_block_id(lua, 3, "next_write", &next_write);
        has_read = read_block_id(lua, 3, "next_read", &next_read);
    }
    luaL_argcheck(lua, !legacy || (!has_write && !has_read), 3,
                  "legacy streams cannot resume with block IDs");
    compressed_stream *wrapper = lua_newuserdatauv(lua, sizeof(*wrapper), 1);
    memset(wrapper, 0, sizeof(*wrapper));
    luaL_setmetatable(lua, COMPRESSED_STREAM_METATABLE);
    lua_pushvalue(lua, 1);
    lua_setiuservalue(lua, -2, 1);
    czarlib_stream transport = stream(&wrapper->context, lua, 1, readable, writable, 0);
    char *error = NULL;
    int status = czarlib_compressed_stream_new(&transport, writable ? stream_flush : NULL,
        legacy, has_write ? &next_write : NULL, has_read ? &next_read : NULL,
        &wrapper->handle, &error);
    if (status != 0) return finish(lua, status, error);
    czarlib_string_free(error);
    return 1;
}

static int compressed_begin(lua_State *lua, compressed_stream *wrapper) {
    if (!wrapper->handle || wrapper->busy) {
        lua_pushnil(lua);
        lua_pushstring(lua, wrapper->busy ? "compressed stream callback cannot reenter the stream"
                                         : "compressed stream is closed");
        return 0;
    }
    luaL_checkstack(lua, 16, "compressed stream callback");
    lua_getiuservalue(lua, 1, 1);
    wrapper->context.lua = lua;
    wrapper->context.index = lua_absindex(lua, -1);
    wrapper->context.error[0] = '\0';
    wrapper->busy = 1;
    return 1;
}

static int compressed_result(lua_State *lua, compressed_stream *wrapper, int status, char *error) {
    wrapper->busy = 0;
    return stream_finish(lua, status, error, &wrapper->context, 1, 0, 0);
}

static int compressed_read(lua_State *lua) {
    compressed_stream *wrapper = luaL_checkudata(lua, 1, COMPRESSED_STREAM_METATABLE);
    lua_Integer requested = luaL_checkinteger(lua, 2);
    luaL_argcheck(lua, requested >= 0, 2, "size must not be negative");
    size_t capacity = requested > MAX_COMPRESSED_READ ? MAX_COMPRESSED_READ : (size_t)requested;
    unsigned char *buffer = lua_newuserdatauv(lua, capacity ? capacity : 1, 0);
    if (!compressed_begin(lua, wrapper)) return 2;
    size_t count = 0;
    char *error = NULL;
    int status = czarlib_compressed_stream_read(wrapper->handle, buffer, capacity, &count, &error);
    wrapper->busy = 0;
    if (status != 0) return stream_finish(lua, status, error, &wrapper->context, 1, 0, 0);
    czarlib_string_free(error);
    lua_pushlstring(lua, (const char *)buffer, count);
    return 1;
}

static int compressed_write(lua_State *lua) {
    compressed_stream *wrapper = luaL_checkudata(lua, 1, COMPRESSED_STREAM_METATABLE);
    size_t length;
    luaL_checktype(lua, 2, LUA_TSTRING);
    const char *data = lua_tolstring(lua, 2, &length);
    if (!compressed_begin(lua, wrapper)) return 2;
    size_t count = 0;
    char *error = NULL;
    int status = czarlib_compressed_stream_write(wrapper->handle,
        (const unsigned char *)data, length, &count, &error);
    wrapper->busy = 0;
    if (status != 0) return stream_finish(lua, status, error, &wrapper->context, 1, 0, 0);
    czarlib_string_free(error);
    lua_pushinteger(lua, (lua_Integer)count);
    return 1;
}

static int compressed_flush(lua_State *lua) {
    compressed_stream *wrapper = luaL_checkudata(lua, 1, COMPRESSED_STREAM_METATABLE);
    if (!compressed_begin(lua, wrapper)) return 2;
    char *error = NULL;
    int status = czarlib_compressed_stream_flush(wrapper->handle, &error);
    return compressed_result(lua, wrapper, status, error);
}

static int compressed_block_id(lua_State *lua, int which) {
    compressed_stream *wrapper = luaL_checkudata(lua, 1, COMPRESSED_STREAM_METATABLE);
    if (!compressed_begin(lua, wrapper)) return 2;
    czarlib_stream_block_id id;
    int present = 0;
    char *error = NULL;
    int status = czarlib_compressed_stream_block_id(wrapper->handle, which, &id, &present, &error);
    wrapper->busy = 0;
    if (status != 0) return stream_finish(lua, status, error, &wrapper->context, 1, 0, 0);
    czarlib_string_free(error);
    if (present) push_block_id(lua, &id);
    else lua_pushnil(lua);
    return 1;
}

static int compressed_last_written(lua_State *lua) { return compressed_block_id(lua, 0); }
static int compressed_last_read(lua_State *lua) { return compressed_block_id(lua, 1); }
static int compressed_next_write(lua_State *lua) { return compressed_block_id(lua, 2); }

static int compressed_close(lua_State *lua) {
    compressed_stream *wrapper = luaL_checkudata(lua, 1, COMPRESSED_STREAM_METATABLE);
    if (wrapper->busy) {
        lua_pushnil(lua);
        lua_pushliteral(lua, "compressed stream callback cannot reenter the stream");
        return 2;
    }
    czarlib_compressed_stream_free(wrapper->handle);
    wrapper->handle = NULL;
    lua_pushnil(lua);
    lua_setiuservalue(lua, 1, 1);
    lua_pushboolean(lua, 1);
    return 1;
}

int luaopen__luazarlib(lua_State *lua) {
    static const luaL_Reg functions[] = {
        {"execute_json", execute_json},
        {"execute_reader_json", execute_reader_json},
        {"rename_archive_entries", rename_archive_entries},
        {"create_archive_from_readers", create_from_readers},
        {"extract_single_file_to_writer", extract_to_writer},
        {"compressed_stream", compressed_new},
        {"send_recoverable_stream", send_recoverable},
        {"receive_recoverable_stream", receive_recoverable},
        {NULL, NULL},
    };
    static const luaL_Reg methods[] = {
        {"read", compressed_read}, {"write", compressed_write}, {"flush", compressed_flush},
        {"last_written_block", compressed_last_written}, {"last_read_block", compressed_last_read},
        {"next_write_block", compressed_next_write}, {"close", compressed_close},
        {"__gc", compressed_close}, {"__close", compressed_close},
        {NULL, NULL},
    };
    luaL_newmetatable(lua, COMPRESSED_STREAM_METATABLE);
    luaL_setfuncs(lua, methods, 0);
    lua_pushvalue(lua, -1);
    lua_setfield(lua, -2, "__index");
    lua_pop(lua, 1);
    luaL_newlib(lua, functions);
    return 1;
}
