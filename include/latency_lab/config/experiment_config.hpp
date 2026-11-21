#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace latency_lab::config {

struct IoUringConfig {
    std::uint32_t queue_depth{256};
    std::uint32_t batch_size{32};
};

struct ServerConfig {
    std::string bind_address{"127.0.0.1"};
    std::uint16_t port{9000};
    std::uint32_t max_connections{256};
    std::uint32_t buffer_size{16 * 1024};
};

struct ExperimentConfig {
    IoUringConfig io_uring{};
    ServerConfig server{};
    std::uint32_t warmup_seconds{2};
    std::uint32_t measurement_seconds{10};

    [[nodiscard]] std::vector<std::string> validate() const;
};

} // namespace latency_lab::config
