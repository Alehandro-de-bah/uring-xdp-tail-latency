#include "latency_lab/config/experiment_config.hpp"

#include <limits>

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

    if (!io_uring.sqpoll && io_uring.sq_thread_idle != 0) {
        errors.emplace_back("io_uring sq_thread_idle requires SQPOLL to be enabled");
    }

    if (measurement_seconds == 0) {
        errors.emplace_back("measurement duration must be greater than zero");
    }

    if (server.max_connections == 0) {
        errors.emplace_back("maximum connection count must be greater than zero");
    }

    if (io_uring.fixed_buffers &&
        server.max_connections >
            static_cast<std::uint32_t>(std::numeric_limits<std::uint16_t>::max()) + 1U) {
        errors.emplace_back("fixed buffers support at most 65536 client connections");
    }

    if (io_uring.fixed_files &&
        server.max_connections > static_cast<std::uint32_t>(std::numeric_limits<int>::max())) {
        errors.emplace_back("fixed files support at most INT_MAX client connections");
    }

    if (server.buffer_size == 0 || server.buffer_size > 1024 * 1024) {
        errors.emplace_back("server buffer size must be between 1 byte and 1 MiB");
    }

    if (server.protocol == ServerProtocol::http) {
        constexpr std::uint32_t minimum_http_buffer_size = 128;
        if (server.buffer_size < minimum_http_buffer_size) {
            errors.emplace_back("HTTP mode requires a buffer size of at least 128 bytes");
        } else if (server.response_body_size > server.buffer_size - minimum_http_buffer_size) {
            errors.emplace_back("HTTP response body must fit in the server buffer");
        }
    } else if (server.response_body_size != 0) {
        errors.emplace_back("HTTP response body size requires HTTP protocol");
    }

    return errors;
}

} // namespace latency_lab::config
