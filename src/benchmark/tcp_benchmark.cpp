#include "latency_lab/benchmark/tcp_benchmark.hpp"

#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <vector>

namespace latency_lab::benchmark {
namespace {

using Clock = std::chrono::steady_clock;
using Nanoseconds = std::chrono::nanoseconds;

class Socket {
  public:
    explicit Socket(int fd = -1) noexcept : fd_(fd) {}
    ~Socket() {
        if (fd_ >= 0) {
            close(fd_);
        }
    }

    Socket(const Socket&) = delete;
    Socket& operator=(const Socket&) = delete;
    Socket(Socket&& other) noexcept : fd_(other.fd_) {
        other.fd_ = -1;
    }

    Socket& operator=(Socket&&) = delete;

    [[nodiscard]] int get() const noexcept {
        return fd_;
    }

  private:
    int fd_;
};

Socket connect_to_server(const TcpBenchmarkConfig& config) {
    addrinfo hints{};
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_protocol = IPPROTO_TCP;

    addrinfo* addresses = nullptr;
    const auto port = std::to_string(config.port);
    const int lookup_result = getaddrinfo(config.host.c_str(), port.c_str(), &hints, &addresses);
    if (lookup_result != 0) {
        throw std::runtime_error(std::string("resolve benchmark host: ") +
                                 gai_strerror(lookup_result));
    }

    int socket_fd = -1;
    int last_error = ECONNREFUSED;
    for (auto* address = addresses; address != nullptr; address = address->ai_next) {
        socket_fd = socket(address->ai_family, address->ai_socktype, address->ai_protocol);
        if (socket_fd < 0) {
            last_error = errno;
            continue;
        }
        if (connect(socket_fd, address->ai_addr, address->ai_addrlen) == 0) {
            break;
        }
        last_error = errno;
        close(socket_fd);
        socket_fd = -1;
    }
    freeaddrinfo(addresses);

    if (socket_fd < 0) {
        throw std::system_error(last_error, std::generic_category(), "connect benchmark client");
    }

    Socket connection(socket_fd);
    int no_delay = 1;
    if (setsockopt(connection.get(), IPPROTO_TCP, TCP_NODELAY, &no_delay, sizeof(no_delay)) < 0) {
        throw std::system_error(errno, std::generic_category(), "set benchmark TCP_NODELAY");
    }
    return connection;
}

void send_all(int fd, const char* data, std::size_t size) {
    std::size_t sent = 0;
    while (sent < size) {
        const auto result = send(fd, data + sent, size - sent, MSG_NOSIGNAL);
        if (result > 0) {
            sent += static_cast<std::size_t>(result);
            continue;
        }
        if (result < 0 && errno == EINTR) {
            continue;
        }
        if (result == 0) {
            throw std::runtime_error("benchmark server closed the connection while sending");
        }
        throw std::system_error(errno, std::generic_category(), "send benchmark request");
    }
}

void receive_all(int fd, char* data, std::size_t size) {
    std::size_t received = 0;
    while (received < size) {
        const auto result = recv(fd, data + received, size - received, 0);
        if (result > 0) {
            received += static_cast<std::size_t>(result);
            continue;
        }
        if (result < 0 && errno == EINTR) {
            continue;
        }
        if (result == 0) {
            throw std::runtime_error("benchmark server closed the connection while receiving");
        }
        throw std::system_error(errno, std::generic_category(), "receive benchmark response");
    }
}

std::int64_t exchange(int fd, const std::vector<char>& payload, std::vector<char>& response) {
    const auto started = Clock::now();
    send_all(fd, payload.data(), payload.size());
    receive_all(fd, response.data(), response.size());
    const auto completed = Clock::now();
    if (std::memcmp(payload.data(), response.data(), payload.size()) != 0) {
        throw std::runtime_error("benchmark server returned a payload different from the request");
    }
    return std::chrono::duration_cast<Nanoseconds>(completed - started).count();
}

std::int64_t percentile(const std::vector<std::int64_t>& sorted_values, double fraction) {
    const auto rank =
        static_cast<std::size_t>(std::ceil(fraction * static_cast<double>(sorted_values.size())));
    return sorted_values[std::max<std::size_t>(rank, 1) - 1];
}

std::uint64_t make_run_id() {
    return static_cast<std::uint64_t>(std::chrono::duration_cast<std::chrono::microseconds>(
                                          std::chrono::system_clock::now().time_since_epoch())
                                          .count());
}

} // namespace

std::string TcpBenchmarkConfig::validate() const {
    if (host.empty()) {
        return "benchmark host must not be empty";
    }
    if (port == 0) {
        return "benchmark port must be between 1 and 65535";
    }
    if (duration_seconds == 0) {
        return "benchmark duration must be greater than zero";
    }
    if (payload_size == 0 || payload_size > 1024 * 1024) {
        return "benchmark payload size must be between 1 byte and 1 MiB";
    }
    if (output_path.empty()) {
        return "benchmark output path must not be empty";
    }
    return {};
}

void run_tcp_benchmark(const TcpBenchmarkConfig& config) {
    const auto validation_error = config.validate();
    if (!validation_error.empty()) {
        throw std::invalid_argument(validation_error);
    }

    auto connection = connect_to_server(config);
    std::vector<char> payload(config.payload_size, 'x');
    std::vector<char> response(config.payload_size);

    const auto warmup_deadline = Clock::now() + std::chrono::seconds(config.warmup_seconds);
    while (Clock::now() < warmup_deadline) {
        static_cast<void>(exchange(connection.get(), payload, response));
    }

    const std::filesystem::path output_path(config.output_path);
    if (!output_path.parent_path().empty()) {
        std::error_code error;
        std::filesystem::create_directories(output_path.parent_path(), error);
        if (error) {
            throw std::system_error(error, "create benchmark output directory");
        }
    }

    std::ofstream output(config.output_path, std::ios::out | std::ios::trunc);
    if (!output) {
        throw std::runtime_error("cannot open benchmark output file: " + config.output_path);
    }
    output << "run_id,sequence,elapsed_ns,latency_ns,payload_bytes\n";

    const auto run_id = make_run_id();
    const auto measurement_started = Clock::now();
    const auto measurement_deadline =
        measurement_started + std::chrono::seconds(config.duration_seconds);
    std::vector<std::int64_t> latencies;
    std::uint64_t sequence = 0;

    while (Clock::now() < measurement_deadline) {
        const auto latency = exchange(connection.get(), payload, response);
        const auto elapsed =
            std::chrono::duration_cast<Nanoseconds>(Clock::now() - measurement_started).count();
        latencies.push_back(latency);
        output << run_id << ',' << sequence << ',' << elapsed << ',' << latency << ','
               << config.payload_size << '\n';
        ++sequence;
    }

    const auto measurement_completed = Clock::now();
    output.flush();
    if (!output) {
        throw std::runtime_error("failed to write benchmark samples to: " + config.output_path);
    }
    if (latencies.empty()) {
        throw std::runtime_error("benchmark completed without collecting latency samples");
    }

    auto sorted_latencies = latencies;
    std::sort(sorted_latencies.begin(), sorted_latencies.end());
    const auto actual_duration =
        std::chrono::duration<double>(measurement_completed - measurement_started).count();
    const auto throughput = static_cast<double>(latencies.size()) / actual_duration;

    std::cout << "Benchmark complete: " << latencies.size() << " requests in " << actual_duration
              << " s\n"
              << "Achieved throughput: " << throughput << " requests/s\n"
              << "Latency (us): P50="
              << static_cast<double>(percentile(sorted_latencies, 0.50)) / 1000.0
              << " P95=" << static_cast<double>(percentile(sorted_latencies, 0.95)) / 1000.0
              << " P99=" << static_cast<double>(percentile(sorted_latencies, 0.99)) / 1000.0
              << " P99.9=" << static_cast<double>(percentile(sorted_latencies, 0.999)) / 1000.0
              << "\nSamples saved to " << config.output_path << '\n';
}

} // namespace latency_lab::benchmark
