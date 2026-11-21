#pragma once

#include <cstdint>
#include <string>

namespace latency_lab::benchmark {

struct TcpBenchmarkConfig {
    std::string host{"127.0.0.1"};
    std::uint16_t port{9000};
    std::uint32_t warmup_seconds{2};
    std::uint32_t duration_seconds{10};
    std::uint32_t payload_size{64};
    std::string output_path{"results/latency.csv"};

    [[nodiscard]] std::string validate() const;
};

void run_tcp_benchmark(const TcpBenchmarkConfig& config);

} // namespace latency_lab::benchmark
