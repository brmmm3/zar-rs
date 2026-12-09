#ifndef CXXZARLIB_STREAM_HPP
#define CXXZARLIB_STREAM_HPP

#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <exception>
#include <functional>
#include <iosfwd>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace cxxzarlib {

struct ArchiveCallbacks;

struct StreamInput {
    std::string path;
    std::reference_wrapper<std::istream> reader;

    StreamInput(std::string path, std::istream &reader);
};

// The archive must initially be empty, seekable, and not opened in append mode.
void create_archive_from_readers(
    std::ostream &archive, const std::vector<StreamInput> &inputs,
    const std::string &options_json = "{}");

// The archive must be seekable and start at offset zero.
std::uint64_t extract_single_file_to_writer(
    std::istream &archive, const std::string &path, std::ostream &output,
    const std::string &options_json = "{}");

// Bounded archive operations; the source must remain unchanged.
// The stream's position is not preserved. Returns the JSON response.
std::string inspect_archive_stream(std::istream &archive, const std::string &operation,
                                   const std::string &options_json);
std::string inspect_archive_stream(std::istream &archive, const std::string &operation,
                                   const std::string &options_json, const ArchiveCallbacks &callbacks);

struct StreamBlockId {
    std::array<std::uint8_t, 16> stream_id;
    std::uint32_t block_index;
};

// The referenced streams must outlive this object. Calls must be serialized.
class CompressedStream {
public:
    CompressedStream(std::istream *input, std::ostream *output, bool legacy = false,
                     const StreamBlockId *next_write = nullptr,
                     const StreamBlockId *next_read = nullptr);
    ~CompressedStream();
    CompressedStream(const CompressedStream &) = delete;
    CompressedStream &operator=(const CompressedStream &) = delete;

    std::size_t read(void *buffer, std::size_t capacity);
    std::size_t write(const void *buffer, std::size_t length);
    void flush();
    bool last_written_block(StreamBlockId &id) const;
    bool last_read_block(StreamBlockId &id) const;
    bool next_write_block(StreamBlockId &id) const;

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
    bool block_id(int which, StreamBlockId &id) const;
};

struct StreamRecoveryOptions {
    std::size_t max_reconnects = 3;
    std::chrono::milliseconds reconnect_delay{100};
};

// Each connector call returns a fresh, bidirectional connection.
class RecoveryConnection {
public:
    virtual ~RecoveryConnection() = default;
    virtual std::size_t read(unsigned char *buffer, std::size_t capacity) = 0;
    virtual std::size_t write(const unsigned char *buffer, std::size_t length) = 0;
    virtual void flush() = 0;
    virtual void close() = 0;
};

using RecoveryConnector = std::function<std::unique_ptr<RecoveryConnection>()>;

// Exposes both the transfer exception (if any) and all recorded close failures.
class RecoveryError : public std::runtime_error {
public:
    RecoveryError(std::exception_ptr transfer_error,
                  std::vector<std::exception_ptr> close_errors,
                  bool close_error_recording_failed);
    std::exception_ptr transfer_error() const noexcept;
    const std::vector<std::exception_ptr> &close_errors() const noexcept;
    bool close_error_recording_failed() const noexcept;

private:
    std::exception_ptr transfer_error_;
    std::vector<std::exception_ptr> close_errors_;
    bool close_error_recording_failed_;
};

void send_recoverable_stream(std::istream &source, const RecoveryConnector &connector,
                             const StreamRecoveryOptions &options = {});
void receive_recoverable_stream(std::ostream &destination, const RecoveryConnector &connector,
                                const StreamRecoveryOptions &options = {});

} // namespace cxxzarlib

#endif
