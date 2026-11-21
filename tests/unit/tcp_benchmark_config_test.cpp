#include "latency_lab/benchmark/tcp_benchmark.hpp"

#include <iostream>

namespace {

int fail(const char* message) {
    std::cerr << message << '\n';
    return 1;
}

} // namespace

int main() {
    using latency_lab::benchmark::TcpBenchmarkConfig;

    if (!TcpBenchmarkConfig{}.validate().empty()) {
        return fail("default benchmark configuration should be valid");
    }

    auto invalid_host = TcpBenchmarkConfig{};
    invalid_host.host.clear();
    if (invalid_host.validate().empty()) {
        return fail("empty benchmark host should be rejected");
    }

    auto invalid_port = TcpBenchmarkConfig{};
    invalid_port.port = 0;
    if (invalid_port.validate().empty()) {
        return fail("zero benchmark port should be rejected");
    }

    auto invalid_duration = TcpBenchmarkConfig{};
    invalid_duration.duration_seconds = 0;
    if (invalid_duration.validate().empty()) {
        return fail("zero benchmark duration should be rejected");
    }

    auto invalid_payload = TcpBenchmarkConfig{};
    invalid_payload.payload_size = 0;
    if (invalid_payload.validate().empty()) {
        return fail("zero benchmark payload size should be rejected");
    }

    auto oversized_payload = TcpBenchmarkConfig{};
    oversized_payload.payload_size = 1024 * 1024 + 1;
    if (oversized_payload.validate().empty()) {
        return fail("benchmark payload greater than 1 MiB should be rejected");
    }

    auto invalid_output = TcpBenchmarkConfig{};
    invalid_output.output_path.clear();
    if (invalid_output.validate().empty()) {
        return fail("empty benchmark output path should be rejected");
    }

    return 0;
}
