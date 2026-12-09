#include "cxxzarlib/stream.hpp"

#include <algorithm>
#include <atomic>
#include <cassert>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <csignal>
#include <cstring>
#include <mutex>
#include <queue>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <thread>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

namespace {

class SocketConnection : public cxxzarlib::RecoveryConnection {
public:
    SocketConnection(int fd, std::string fault, std::atomic<int> &closes)
        : fd_(fd), fault_(std::move(fault)), closes_(closes) {}
    ~SocketConnection() override {
        if (fd_ >= 0) ::close(fd_);
    }

    std::size_t read(unsigned char *buffer, std::size_t capacity) override {
        const auto n = ::read(fd_, buffer, std::min<std::size_t>(capacity, 103));
        if (n < 0) throw std::system_error(errno, std::system_category(), "read");
        if (n > 0 && fault_ == "lost_ack") {
            fault_.clear();
            ::shutdown(fd_, SHUT_RDWR);
            throw std::system_error(std::make_error_code(std::errc::connection_reset));
        }
        return static_cast<std::size_t>(n);
    }

    std::size_t write(const unsigned char *buffer, std::size_t length) override {
        ++writes_;
        if (fault_ == "partial" && writes_ > 2) {
            fault_.clear();
            ::shutdown(fd_, SHUT_RDWR);
            throw std::system_error(std::make_error_code(std::errc::connection_reset));
        }
        const auto limit = fault_ == "partial" && writes_ == 2 ? 20u : 127u;
        const auto n = ::write(fd_, buffer, std::min<std::size_t>(length, limit));
        if (n < 0) throw std::system_error(errno, std::system_category(), "write");
        return static_cast<std::size_t>(n);
    }

    void flush() override {
        if (fault_ == "flush") {
            fault_.clear();
            ::shutdown(fd_, SHUT_RDWR);
            throw std::system_error(std::make_error_code(std::errc::connection_reset));
        }
    }

    void close() override {
        ++closes_;
        const int fd = fd_;
        fd_ = -1;
        if (::close(fd) != 0) throw std::system_error(errno, std::system_category(), "close");
        if (fault_ == "close") throw std::runtime_error("close failed");
    }

private:
    int fd_;
    std::string fault_;
    std::atomic<int> &closes_;
    int writes_ = 0;
};

struct Endpoints {
    std::mutex mutex;
    std::condition_variable ready;
    std::queue<int> pending;
    std::atomic<int> sender_closes{0};
    std::atomic<int> receiver_closes{0};
    int send_attempts = 0;
    int receive_attempts = 0;
};

void exercise(const std::string &fault) {
    Endpoints endpoints;
    cxxzarlib::RecoveryConnector sender = [&] {
        ++endpoints.send_attempts;
        if (fault == "connect" && endpoints.send_attempts == 1)
            throw std::system_error(std::make_error_code(std::errc::connection_refused));
        int sockets[2];
        if (::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets) != 0)
            throw std::system_error(errno, std::system_category(), "socketpair");
        const timeval timeout{5, 0};
        for (int fd : sockets) {
            assert(::setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) == 0);
            assert(::setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout)) == 0);
        }
        {
            std::lock_guard<std::mutex> guard(endpoints.mutex);
            endpoints.pending.push(sockets[1]);
        }
        endpoints.ready.notify_one();
        return std::unique_ptr<cxxzarlib::RecoveryConnection>(new SocketConnection(
            sockets[0], endpoints.send_attempts == 1 ? fault : "", endpoints.sender_closes));
    };
    cxxzarlib::RecoveryConnector receiver = [&] {
        ++endpoints.receive_attempts;
        std::unique_lock<std::mutex> guard(endpoints.mutex);
        if (!endpoints.ready.wait_for(guard, std::chrono::seconds(5),
                                       [&] { return !endpoints.pending.empty(); }))
            throw std::system_error(std::make_error_code(std::errc::timed_out));
        const int fd = endpoints.pending.front();
        endpoints.pending.pop();
        return std::unique_ptr<cxxzarlib::RecoveryConnection>(
            new SocketConnection(fd, "", endpoints.receiver_closes));
    };
    cxxzarlib::StreamRecoveryOptions options;
    options.max_reconnects = 3;
    options.reconnect_delay = std::chrono::milliseconds(0);
    std::string payload(1060000, '\0');
    for (std::size_t i = 0; i < payload.size(); ++i)
        payload[i] = static_cast<char>(i % 251);
    std::istringstream input(payload);
    std::ostringstream output;
    std::exception_ptr receiver_error;
    std::thread worker([&] {
        try {
            cxxzarlib::receive_recoverable_stream(output, receiver, options);
        } catch (...) {
            receiver_error = std::current_exception();
        }
    });
    std::exception_ptr sender_error;
    try {
        cxxzarlib::send_recoverable_stream(input, sender, options);
    } catch (...) {
        sender_error = std::current_exception();
    }
    worker.join();
    if (fault == "close") {
        assert(sender_error);
        try {
            std::rethrow_exception(sender_error);
        } catch (const cxxzarlib::RecoveryError &error) {
            assert(!error.transfer_error() && error.close_errors().size() == 1);
        }
    } else if (sender_error) {
        std::rethrow_exception(sender_error);
    }
    if (receiver_error) std::rethrow_exception(receiver_error);
    assert(output.str() == payload);
    const int connections = fault == "partial" || fault == "lost_ack" || fault == "flush" ? 2 : 1;
    assert(endpoints.sender_closes == connections);
    assert(endpoints.receiver_closes == connections);
    assert(endpoints.receive_attempts == connections);
    assert(endpoints.send_attempts == connections + (fault == "connect" ? 1 : 0));
}

class FailingConnection : public cxxzarlib::RecoveryConnection {
public:
    explicit FailingConnection(int &closed) : closed_(closed) {}
    std::size_t read(unsigned char *, std::size_t) override { return 0; }
    std::size_t write(const unsigned char *, std::size_t) override {
        throw std::system_error(std::make_error_code(std::errc::connection_reset));
    }
    void flush() override {}
    void close() override { ++closed_; throw std::runtime_error("close failed"); }
private:
    int &closed_;
};

class InvalidConnection : public cxxzarlib::RecoveryConnection {
public:
    explicit InvalidConnection(int &closed) : closed_(closed) {}
    std::size_t read(unsigned char *, std::size_t) override { return 0; }
    std::size_t write(const unsigned char *, std::size_t size) override { return size + 1; }
    void flush() override {}
    void close() override { ++closed_; }
private:
    int &closed_;
};

void test_errors() {
    int attempts = 0;
    cxxzarlib::RecoveryConnector unavailable = [&]() -> std::unique_ptr<cxxzarlib::RecoveryConnection> {
        ++attempts;
        throw std::system_error(std::make_error_code(std::errc::connection_refused));
    };
    cxxzarlib::StreamRecoveryOptions options;
    options.max_reconnects = 2;
    options.reconnect_delay = std::chrono::milliseconds(0);
    std::istringstream source("data");
    try {
        cxxzarlib::send_recoverable_stream(source, unavailable, options);
        assert(false);
    } catch (const std::system_error &error) {
        assert(error.code() == std::errc::connection_refused);
    }
    assert(attempts == 3);

    int closed = 0;
    cxxzarlib::RecoveryConnector failing = [&] {
        return std::unique_ptr<cxxzarlib::RecoveryConnection>(new FailingConnection(closed));
    };
    source.clear();
    source.seekg(0);
    try {
        cxxzarlib::send_recoverable_stream(source, failing, options);
        assert(false);
    } catch (const cxxzarlib::RecoveryError &error) {
        assert(error.transfer_error());
        assert(error.close_errors().size() == 3);
        assert(!error.close_error_recording_failed());
        try {
            std::rethrow_exception(error.transfer_error());
        } catch (const std::system_error &inner) {
            assert(inner.code() == std::errc::connection_reset);
        }
        for (const auto &close_error : error.close_errors()) {
            try {
                std::rethrow_exception(close_error);
            } catch (const std::runtime_error &inner) {
                assert(std::string(inner.what()) == "close failed");
            }
        }
    }
    assert(closed == 3);

    int invalid_closed = 0;
    cxxzarlib::RecoveryConnector invalid = [&] {
        return std::unique_ptr<cxxzarlib::RecoveryConnection>(new InvalidConnection(invalid_closed));
    };
    source.clear();
    source.seekg(0);
    try {
        cxxzarlib::send_recoverable_stream(source, invalid, options);
        assert(false);
    } catch (const std::runtime_error &error) {
        assert(std::string(error.what()).find("invalid count") != std::string::npos);
    }
    assert(invalid_closed == 1);

    cxxzarlib::RecoveryConnector empty = [] {
        return std::unique_ptr<cxxzarlib::RecoveryConnection>();
    };
    source.clear();
    source.seekg(0);
    try {
        cxxzarlib::send_recoverable_stream(source, empty, options);
        assert(false);
    } catch (const std::runtime_error &error) {
        assert(std::string(error.what()).find("returned null") != std::string::npos);
    }

    std::istringstream bad_source("data");
    bad_source.setstate(std::ios::badbit);
    try {
        cxxzarlib::send_recoverable_stream(bad_source, unavailable, options);
        assert(false);
    } catch (const std::runtime_error &error) {
        assert(std::string(error.what()).find("input stream read failed") != std::string::npos);
    }
    assert(attempts == 3);

    source.clear();
    source.seekg(0);
    options.reconnect_delay = std::chrono::milliseconds(-1);
    try {
        cxxzarlib::send_recoverable_stream(source, unavailable, options);
        assert(false);
    } catch (const std::invalid_argument &) {
    }
    assert(attempts == 3);
}

} // namespace

int main() {
    std::signal(SIGPIPE, SIG_IGN);
    ::alarm(30);
    for (const std::string fault : {"none", "connect", "partial", "lost_ack", "flush", "close"})
        exercise(fault);
    test_errors();
}
