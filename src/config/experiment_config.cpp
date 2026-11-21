#include "latency_lab/config/experiment_config.hpp"

namespace latency_lab::config {

std::vector<std::string> ExperimentConfig::validate() const {
    std::vector<std::string> errors;

    if (io_uring.queue_depth == 0) {
        errors.emplace_back("io_uring queue depth must be greater than zero");
    }

    if (io_uring.batch_size == 0) {
        errors.emplace_back("io_uring batch size must be greater than zero");
    } else if (io_uring.batch_size > io_uring.queue_depth) {
        errors.emplace_back("io_uring batch size must not exceed queue depth");
    }

    if (measurement_seconds == 0) {
        errors.emplace_back("measurement duration must be greater than zero");
    }

    if (server.max_connections == 0) {
        errors.emplace_back("maximum connection count must be greater than zero");
    }

    if (server.buffer_size == 0 || server.buffer_size > 1024 * 1024) {
        errors.emplace_back("server buffer size must be between 1 byte and 1 MiB");
    }

    return errors;
}

} // namespace latency_lab::config
