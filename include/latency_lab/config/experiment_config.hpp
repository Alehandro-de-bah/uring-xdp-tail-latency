#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace latency_lab::config {

struct IoUringConfig {
    std::uint32_t queue_depth{256};
    std::uint32_t batch_size{32};
};

struct ExperimentConfig {
    IoUringConfig io_uring{};
    std::uint32_t warmup_seconds{2};
    std::uint32_t measurement_seconds{10};

    [[nodiscard]] std::vector<std::string> validate() const;
};

}  // namespace latency_lab::config
