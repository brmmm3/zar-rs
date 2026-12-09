#include "cxxzarlib/stream.hpp"
#include "czarlib.h"
#include "controls_internal.hpp"

#include <algorithm>
#include <ios>
#include <istream>
#include <limits>
#include <memory>
#include <ostream>
#include <stdexcept>
#include <system_error>
#include <utility>

namespace cxxzarlib {
namespace {

constexpr std::size_t max_transfer = 64 * 1024;

struct Context {
    std::istream *input = nullptr;
    std::ostream *output = nullptr;
    const char *error = nullptr;
};

int read_stream(void *opaque, unsigned char *buffer, std::size_t capacity,
                std::size_t *count) noexcept {
    auto &ctx = *static_cast<Context *>(opaque);
    *count = 0;
    try {
        const auto size = static_cast<std::streamsize>(
            std::min(capacity, max_transfer));
        try {
            ctx.input->read(reinterpret_cast<char *>(buffer), size);
        } catch (const std::ios_base::failure &) {
            if (!ctx.input->eof() || ctx.input->bad()) throw;
        }
        if (ctx.input->bad() || (ctx.input->fail() && !ctx.input->eof())) {
            ctx.error = "input stream read failed";
            return 1;
        }
        *count = static_cast<std::size_t>(ctx.input->gcount());
        if (ctx.input->eof()) {
            ctx.input->clear(ctx.input->rdstate() &
                             ~(std::ios::eofbit | std::ios::failbit));
        }
        return 0;
    } catch (...) {
        ctx.error = "input stream read failed or threw an exception";
        return 1;
    }
}

int write_stream(void *opaque, const unsigned char *buffer, std::size_t length,
                 std::size_t *count) noexcept {
    auto &ctx = *static_cast<Context *>(opaque);
    *count = 0;
    try {
        const auto size = std::min(length, max_transfer);
        ctx.output->write(reinterpret_cast<const char *>(buffer),
                          static_cast<std::streamsize>(size));
        if (!*ctx.output) {
            ctx.error = "output stream write failed";
            return 1;
        }
        *count = size;
        return 0;
    } catch (...) {
        ctx.error = "output stream write failed or threw an exception";
        return 1;
    }
}

int flush_stream(void *opaque) noexcept {
    auto &ctx = *static_cast<Context *>(opaque);
    try {
        ctx.output->flush();
        if (*ctx.output) return 0;
        ctx.error = "output stream flush failed";
    } catch (...) {
        ctx.error = "output stream flush failed or threw an exception";
    }
    return 1;
}

int seek_stream(void *opaque, std::int32_t origin, std::int64_t offset,
                std::uint64_t *position) noexcept {
    auto &ctx = *static_cast<Context *>(opaque);
    try {
        std::ios_base::seekdir direction;
        switch (origin) {
        case 0: direction = std::ios::beg; break;
        case 1: direction = std::ios::cur; break;
        case 2: direction = std::ios::end; break;
        default: throw std::runtime_error("invalid seek origin");
        }
        const auto delta = static_cast<std::streamoff>(offset);
        if (static_cast<std::int64_t>(delta) != offset)
            throw std::runtime_error("seek offset out of range");
        std::streampos result;
        if (ctx.input) {
            ctx.input->seekg(delta, direction);
            result = ctx.input->tellg();
        } else {
            ctx.output->seekp(delta, direction);
            result = ctx.output->tellp();
        }
        const auto absolute = static_cast<std::streamoff>(result);
        if (absolute < 0 ||
            static_cast<std::uintmax_t>(absolute) >
                static_cast<std::uintmax_t>(std::numeric_limits<std::int64_t>::max()))
            throw std::runtime_error("invalid seek result");
        *position = static_cast<std::uint64_t>(absolute);
        return 0;
    } catch (...) {
        ctx.error = "archive stream seek failed or threw an exception";
        return 1;
    }
}

void check_c_string(const std::string &value, const char *what) {
    if (value.find('\0') != std::string::npos)
        throw std::invalid_argument(std::string(what) + " contains a NUL byte");
}

void check_result(int status, char *error, const Context &archive,
                  const Context *output, const std::vector<Context> *inputs) {
    std::unique_ptr<char, decltype(&czarlib_string_free)> message(
        error, &czarlib_string_free);
    if (status == 0) return;
    std::string detail = message ? message.get() : "streaming operation failed";
    const char *callback_error = archive.error;
    if (!callback_error && output) callback_error = output->error;
    if (!callback_error && inputs) {
        for (const auto &input : *inputs) {
            if (input.error) {
                callback_error = input.error;
                break;
            }
        }
    }
    if (callback_error) detail += std::string(": ") + callback_error;
    throw std::runtime_error(detail);
}

struct RecoveryContext {
    const RecoveryConnector &connector;
    std::exception_ptr last_error;
    std::vector<std::exception_ptr> close_errors;
    bool close_error_recording_failed = false;
};

struct RecoveryConnectionContext {
    RecoveryContext *owner;
    std::unique_ptr<RecoveryConnection> connection;
};

int recovery_failure(RecoveryContext &ctx) noexcept {
    ctx.last_error = std::current_exception();
    try {
        std::rethrow_exception(ctx.last_error);
    } catch (const std::system_error &error) {
        const auto code = error.code();
        if (code == std::errc::broken_pipe) return CZARLIB_RECOVERY_BROKEN_PIPE;
        if (code == std::errc::connection_aborted) return CZARLIB_RECOVERY_CONNECTION_ABORTED;
        if (code == std::errc::connection_reset) return CZARLIB_RECOVERY_CONNECTION_RESET;
        if (code == std::errc::connection_refused) return CZARLIB_RECOVERY_CONNECTION_REFUSED;
        if (code == std::errc::not_connected) return CZARLIB_RECOVERY_NOT_CONNECTED;
        if (code == std::errc::timed_out) return CZARLIB_RECOVERY_TIMED_OUT;
        if (code == std::errc::resource_unavailable_try_again ||
            code == std::errc::operation_would_block) return CZARLIB_RECOVERY_WOULD_BLOCK;
    } catch (...) {
    }
    return CZARLIB_RECOVERY_ERROR;
}

int recovery_read(void *opaque, unsigned char *buffer, std::size_t capacity,
                  std::size_t *count) noexcept {
    auto &ctx = *static_cast<RecoveryConnectionContext *>(opaque);
    *count = 0;
    try {
        const auto limit = std::min(capacity, max_transfer);
        const auto n = ctx.connection->read(buffer, limit);
        if (n > limit) throw std::runtime_error("recovery read returned an invalid count");
        *count = n;
        return CZARLIB_RECOVERY_OK;
    } catch (...) {
        return recovery_failure(*ctx.owner);
    }
}

int recovery_write(void *opaque, const unsigned char *buffer, std::size_t length,
                   std::size_t *count) noexcept {
    auto &ctx = *static_cast<RecoveryConnectionContext *>(opaque);
    *count = 0;
    try {
        const auto limit = std::min(length, max_transfer);
        const auto n = ctx.connection->write(buffer, limit);
        if (n > limit) throw std::runtime_error("recovery write returned an invalid count");
        *count = n;
        return CZARLIB_RECOVERY_OK;
    } catch (...) {
        return recovery_failure(*ctx.owner);
    }
}

int recovery_flush(void *opaque) noexcept {
    auto &ctx = *static_cast<RecoveryConnectionContext *>(opaque);
    try {
        ctx.connection->flush();
        return CZARLIB_RECOVERY_OK;
    } catch (...) {
        return recovery_failure(*ctx.owner);
    }
}

void recovery_release(void *opaque) noexcept {
    std::unique_ptr<RecoveryConnectionContext> ctx(
        static_cast<RecoveryConnectionContext *>(opaque));
    try {
        ctx->connection->close();
    } catch (...) {
        try {
            ctx->owner->close_errors.push_back(std::current_exception());
        } catch (...) {
            ctx->owner->close_error_recording_failed = true;
        }
    }
}

int recovery_connect(void *opaque, czarlib_recovery_connection *out) noexcept {
    auto &ctx = *static_cast<RecoveryContext *>(opaque);
    try {
        std::unique_ptr<RecoveryConnectionContext> connection(new RecoveryConnectionContext{&ctx, nullptr});
        connection->connection = ctx.connector();
        if (!connection->connection) throw std::runtime_error("recovery connector returned null");
        ctx.last_error = nullptr;
        out->stream = {connection.get(), recovery_read, recovery_write, nullptr};
        out->flush = recovery_flush;
        out->release = recovery_release;
        connection.release();
        return CZARLIB_RECOVERY_OK;
    } catch (...) {
        return recovery_failure(ctx);
    }
}

void recoverable_transfer(Context &endpoint, const RecoveryConnector &connector,
                          const StreamRecoveryOptions &options, bool sending) {
    if (!connector) throw std::invalid_argument("recovery connector is empty");
    if (options.reconnect_delay.count() < 0)
        throw std::invalid_argument("recovery delay must not be negative");
    RecoveryContext ctx{connector, nullptr, {}, false};
    czarlib_stream stream = {&endpoint, sending ? read_stream : nullptr,
                             sending ? nullptr : write_stream, nullptr};
    char *message = nullptr;
    const auto delay = static_cast<std::uint64_t>(options.reconnect_delay.count());
    const int status = sending
        ? czarlib_send_recoverable_stream(&stream, &ctx, recovery_connect,
                                          options.max_reconnects, delay, &message)
        : czarlib_receive_recoverable_stream(&stream, &ctx, recovery_connect,
                                             options.max_reconnects, delay, &message);
    std::exception_ptr transfer_error;
    try {
        std::unique_ptr<char, decltype(&czarlib_string_free)> guard(message, &czarlib_string_free);
        if (status != 0 && ctx.last_error) std::rethrow_exception(ctx.last_error);
        check_result(status, guard.release(), endpoint, nullptr, nullptr);
    } catch (...) {
        transfer_error = std::current_exception();
    }
    if (!ctx.close_errors.empty() || ctx.close_error_recording_failed)
        throw RecoveryError(transfer_error, std::move(ctx.close_errors), ctx.close_error_recording_failed);
    if (transfer_error) std::rethrow_exception(transfer_error);
}

} // namespace

StreamInput::StreamInput(std::string path_value, std::istream &reader_value)
    : path(std::move(path_value)), reader(reader_value) {}

std::string inspect_archive_stream(std::istream &archive, const std::string &operation,
                                   const std::string &options_json) {
    check_c_string(operation, "operation");
    check_c_string(options_json, "options JSON");
    Context context{&archive, nullptr, nullptr};
    const czarlib_stream source{&context, read_stream, nullptr, seek_stream};
    char *response = nullptr;
    char *error = nullptr;
    const int status = czarlib_execute_reader_json(
        &source, operation.c_str(), options_json.c_str(), &response, &error);
    std::unique_ptr<char, decltype(&czarlib_string_free)> result(response, &czarlib_string_free);
    check_result(status, error, context, nullptr, nullptr);
    if (!result) throw std::runtime_error("czarlib returned no response");
    return result.get();
}

std::string inspect_archive_stream(std::istream &archive, const std::string &operation,
                                   const std::string &options_json, const ArchiveCallbacks &callbacks) {
    check_c_string(operation, "operation");
    check_c_string(options_json, "options JSON");
    Context context{&archive, nullptr, nullptr};
    const czarlib_stream source{&context, read_stream, nullptr, seek_stream};
    char *response = nullptr;
    char *error = nullptr;
    const int status = reader_with_callbacks(source, operation, options_json, callbacks, &response, &error);
    std::unique_ptr<char, decltype(&czarlib_string_free)> result(response, &czarlib_string_free);
    check_result(status, error, context, nullptr, nullptr);
    if (!result) throw std::runtime_error("czarlib returned no response");
    return result.get();
}

void create_archive_from_readers(std::ostream &archive,
                                 const std::vector<StreamInput> &inputs,
                                 const std::string &options_json) {
    check_c_string(options_json, "options JSON");
    Context archive_ctx;
    archive_ctx.output = &archive;
    const czarlib_stream archive_stream = {
        &archive_ctx, nullptr, write_stream, seek_stream};
    std::vector<Context> contexts(inputs.size());
    std::vector<czarlib_stream_input> c_inputs;
    c_inputs.reserve(inputs.size());
    for (std::size_t i = 0; i < inputs.size(); ++i) {
        check_c_string(inputs[i].path, "input path");
        contexts[i].input = &inputs[i].reader.get();
        c_inputs.push_back({inputs[i].path.c_str(),
                            {&contexts[i], read_stream, nullptr, nullptr}});
    }
    char *error = nullptr;
    const int status = czarlib_create_archive_from_readers(
        &archive_stream, c_inputs.data(), c_inputs.size(),
        options_json.c_str(), &error);
    check_result(status, error, archive_ctx, nullptr, &contexts);
}

std::uint64_t extract_single_file_to_writer(std::istream &archive,
                                           const std::string &path,
                                           std::ostream &output,
                                           const std::string &options_json) {
    check_c_string(path, "archive path");
    check_c_string(options_json, "options JSON");
    Context archive_ctx;
    archive_ctx.input = &archive;
    Context output_ctx;
    output_ctx.output = &output;
    const czarlib_stream archive_stream = {
        &archive_ctx, read_stream, nullptr, seek_stream};
    const czarlib_stream output_stream = {
        &output_ctx, nullptr, write_stream, nullptr};
    std::uint64_t written = 0;
    char *error = nullptr;
    const int status = czarlib_extract_single_file_to_writer(
        &archive_stream, path.c_str(), &output_stream, options_json.c_str(),
        &written, &error);
    check_result(status, error, archive_ctx, &output_ctx, nullptr);
    return written;
}

struct CompressedStream::Impl {
    Context context;
    czarlib_compressed_stream *handle = nullptr;

    ~Impl() { czarlib_compressed_stream_free(handle); }

    void check(int status, char *error) {
        check_result(status, error, context, nullptr, nullptr);
    }
};

CompressedStream::CompressedStream(std::istream *input, std::ostream *output,
                                 bool legacy, const StreamBlockId *next_write,
                                 const StreamBlockId *next_read)
    : impl_(new Impl) {
    impl_->context.input = input;
    impl_->context.output = output;
    const czarlib_stream transport = {
        &impl_->context, input ? read_stream : nullptr,
        output ? write_stream : nullptr, nullptr};
    czarlib_stream_block_id write_id = {}, read_id = {};
    if (next_write) {
        std::copy(next_write->stream_id.begin(), next_write->stream_id.end(), write_id.stream_id);
        write_id.block_index = next_write->block_index;
    }
    if (next_read) {
        std::copy(next_read->stream_id.begin(), next_read->stream_id.end(), read_id.stream_id);
        read_id.block_index = next_read->block_index;
    }
    char *error = nullptr;
    const int status = czarlib_compressed_stream_new(
        &transport, output ? flush_stream : nullptr, legacy ? 1 : 0,
        next_write ? &write_id : nullptr, next_read ? &read_id : nullptr,
        &impl_->handle, &error);
    impl_->check(status, error);
}

CompressedStream::~CompressedStream() = default;

std::size_t CompressedStream::read(void *buffer, std::size_t capacity) {
    impl_->context.error = nullptr;
    std::size_t count = 0;
    char *error = nullptr;
    const int status = czarlib_compressed_stream_read(
        impl_->handle, static_cast<unsigned char *>(buffer), capacity, &count, &error);
    impl_->check(status, error);
    return count;
}

std::size_t CompressedStream::write(const void *buffer, std::size_t length) {
    impl_->context.error = nullptr;
    std::size_t count = 0;
    char *error = nullptr;
    const int status = czarlib_compressed_stream_write(
        impl_->handle, static_cast<const unsigned char *>(buffer), length, &count, &error);
    impl_->check(status, error);
    return count;
}

void CompressedStream::flush() {
    impl_->context.error = nullptr;
    char *error = nullptr;
    const int status = czarlib_compressed_stream_flush(impl_->handle, &error);
    impl_->check(status, error);
}

bool CompressedStream::block_id(int which, StreamBlockId &id) const {
    impl_->context.error = nullptr;
    czarlib_stream_block_id value = {};
    int present = 0;
    char *error = nullptr;
    const int status = czarlib_compressed_stream_block_id(
        impl_->handle, which, &value, &present, &error);
    impl_->check(status, error);
    if (present) {
        std::copy(value.stream_id, value.stream_id + 16, id.stream_id.begin());
        id.block_index = value.block_index;
    }
    return present != 0;
}

bool CompressedStream::last_written_block(StreamBlockId &id) const {
    return block_id(0, id);
}
bool CompressedStream::last_read_block(StreamBlockId &id) const {
    return block_id(1, id);
}
bool CompressedStream::next_write_block(StreamBlockId &id) const {
    return block_id(2, id);
}

RecoveryError::RecoveryError(std::exception_ptr transfer_error,
                             std::vector<std::exception_ptr> close_errors,
                             bool close_error_recording_failed)
    : std::runtime_error("recoverable transfer connection cleanup failed"),
      transfer_error_(std::move(transfer_error)), close_errors_(std::move(close_errors)),
      close_error_recording_failed_(close_error_recording_failed) {}

std::exception_ptr RecoveryError::transfer_error() const noexcept {
    return transfer_error_;
}

const std::vector<std::exception_ptr> &RecoveryError::close_errors() const noexcept {
    return close_errors_;
}

bool RecoveryError::close_error_recording_failed() const noexcept {
    return close_error_recording_failed_;
}

void send_recoverable_stream(std::istream &source, const RecoveryConnector &connector,
                             const StreamRecoveryOptions &options) {
    Context endpoint;
    endpoint.input = &source;
    recoverable_transfer(endpoint, connector, options, true);
}

void receive_recoverable_stream(std::ostream &destination, const RecoveryConnector &connector,
                                const StreamRecoveryOptions &options) {
    Context endpoint;
    endpoint.output = &destination;
    recoverable_transfer(endpoint, connector, options, false);
}

} // namespace cxxzarlib
