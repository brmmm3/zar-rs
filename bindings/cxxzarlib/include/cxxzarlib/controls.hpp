#ifndef CXXZARLIB_CONTROLS_HPP
#define CXXZARLIB_CONTROLS_HPP

#include <cstdint>
#include <functional>
#include <string>

namespace cxxzarlib {

enum class ProgressEvent : std::uint32_t {
    Message, Advance, Total, StartPhase, ResetPhase, InputSummary, ExtractionSummary, Warning
};
enum class OverwriteDecision { Yes, No, Always, Never };

// Callbacks may run concurrently on native worker threads.
struct ArchiveCallbacks {
    std::function<void(ProgressEvent, const std::string &, std::uint64_t)> on_progress;
    std::function<bool()> is_cancelled;
    std::function<OverwriteDecision(const std::string &)> confirm_overwrite;
};

// Callback exceptions are rethrown after the operation returns.
std::string execute_json_with_callbacks(const std::string &operation,
                                        const std::string &request_json,
                                        const ArchiveCallbacks &callbacks);

} // namespace cxxzarlib

#endif
