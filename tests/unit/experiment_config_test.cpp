#include "latency_lab/config/experiment_config.hpp"

#include <iostream>

namespace {

int fail(const char* message) {
    std::cerr << message << '\n';
    return 1;
}

} // namespace

int main() {
    using latency_lab::config::ExperimentConfig;

    if (!ExperimentConfig{}.validate().empty()) {
        return fail("default configuration should be valid");
    }

    auto invalid_queue = ExperimentConfig{};
    invalid_queue.io_uring.queue_depth = 0;
    if (invalid_queue.validate().empty()) {
        return fail("zero queue depth should be rejected");
    }

    auto invalid_zero_batch = ExperimentConfig{};
    invalid_zero_batch.io_uring.batch_size = 0;
    if (invalid_zero_batch.validate().empty()) {
        return fail("zero batch size should be rejected");
    }

    auto invalid_batch = ExperimentConfig{};
    invalid_batch.io_uring.batch_size = invalid_batch.io_uring.queue_depth + 1;
    if (invalid_batch.validate().empty()) {
        return fail("batch size greater than queue depth should be rejected");
    }

    auto invalid_duration = ExperimentConfig{};
    invalid_duration.measurement_seconds = 0;
    if (invalid_duration.validate().empty()) {
        return fail("zero measurement duration should be rejected");
    }

    auto invalid_connection_limit = ExperimentConfig{};
    invalid_connection_limit.server.max_connections = 0;
    if (invalid_connection_limit.validate().empty()) {
        return fail("zero maximum connection count should be rejected");
    }

    auto invalid_buffer_size = ExperimentConfig{};
    invalid_buffer_size.server.buffer_size = 0;
    if (invalid_buffer_size.validate().empty()) {
        return fail("zero server buffer size should be rejected");
    }

    auto oversized_buffer = ExperimentConfig{};
    oversized_buffer.server.buffer_size = 1024 * 1024 + 1;
    if (oversized_buffer.validate().empty()) {
        return fail("server buffer size greater than 1 MiB should be rejected");
    }

    return 0;
}
