#include "controls_internal.hpp"

#include <exception>
#include <memory>
#include <mutex>
#include <stdexcept>

namespace cxxzarlib {
namespace {

struct Context {
    const ArchiveCallbacks &callbacks;
    std::mutex mutex;
    std::exception_ptr error;

    explicit Context(const ArchiveCallbacks &value) : callbacks(value) {}
    bool failed() {
        std::lock_guard<std::mutex> guard(mutex);
        return static_cast<bool>(error);
    }
    void capture() {
        std::lock_guard<std::mutex> guard(mutex);
        if (!error) error = std::current_exception();
    }
};

int event(void *opaque, std::uint32_t kind, const char *message, std::uint64_t value) noexcept {
    auto &context = *static_cast<Context *>(opaque);
    if (context.failed()) return 1;
    try {
        context.callbacks.on_progress(static_cast<ProgressEvent>(kind), message, value);
        return 0;
    } catch (...) {
        context.capture();
        return 1;
    }
}

int cancelled(void *opaque) noexcept {
    auto &context = *static_cast<Context *>(opaque);
    if (context.failed()) return -1;
    try {
        return context.callbacks.is_cancelled() ? 1 : 0;
    } catch (...) {
        context.capture();
        return -1;
    }
}

int confirm(void *opaque, const char *prompt) noexcept {
    auto &context = *static_cast<Context *>(opaque);
    if (context.failed()) return -1;
    try {
        auto decision = static_cast<int>(context.callbacks.confirm_overwrite(prompt));
        if (decision < CZARLIB_OVERWRITE_YES || decision > CZARLIB_OVERWRITE_NEVER)
            throw std::invalid_argument("invalid overwrite decision");
        return decision;
    } catch (...) {
        context.capture();
        return -1;
    }
}

} // namespace

int reader_with_callbacks(const czarlib_stream &archive, const std::string &operation,
                          const std::string &options, const ArchiveCallbacks &callbacks,
                          char **response, char **error) {
    Context context(callbacks);
    czarlib_progress_callbacks native{
        &context, callbacks.on_progress ? event : nullptr,
        callbacks.is_cancelled ? cancelled : nullptr,
        callbacks.confirm_overwrite ? confirm : nullptr
    };
    const int status = czarlib_execute_reader_json_with_callbacks(
        &archive, operation.c_str(), options.c_str(), &native, response, error);
    if (context.error) {
        czarlib_string_free(*response);
        czarlib_string_free(*error);
        *response = nullptr;
        *error = nullptr;
        std::rethrow_exception(context.error);
    }
    return status;
}

std::string execute_json_with_callbacks(const std::string &operation,
                                        const std::string &request_json,
                                        const ArchiveCallbacks &callbacks) {
    if (operation.find('\0') != std::string::npos || request_json.find('\0') != std::string::npos)
        throw std::invalid_argument("operation and request must not contain NUL");
    Context context(callbacks);
    czarlib_progress_callbacks native{
        &context, callbacks.on_progress ? event : nullptr,
        callbacks.is_cancelled ? cancelled : nullptr,
        callbacks.confirm_overwrite ? confirm : nullptr
    };
    char *response = nullptr;
    char *error = nullptr;
    auto status = czarlib_execute_json_with_callbacks(
        operation.c_str(), request_json.c_str(), &native, &response, &error);
    std::unique_ptr<char, decltype(&czarlib_string_free)> response_owner(response, czarlib_string_free);
    std::unique_ptr<char, decltype(&czarlib_string_free)> error_owner(error, czarlib_string_free);
    if (context.error) std::rethrow_exception(context.error);
    if (status != 0) throw std::runtime_error(error ? error : "czarlib operation failed");
    if (!response) throw std::runtime_error("czarlib returned no response");
    return response;
}

} // namespace cxxzarlib
