#include "latency_lab/config/experiment_config.hpp"

#include <iostream>
#include <limits>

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

    auto invalid_sq_thread_idle = ExperimentConfig{};
    invalid_sq_thread_idle.io_uring.sq_thread_idle = 10;
    if (invalid_sq_thread_idle.validate().empty()) {
        return fail("SQPOLL idle time without SQPOLL should be rejected");
    }

    auto valid_sqpoll = ExperimentConfig{};
    valid_sqpoll.io_uring.sqpoll = true;
    valid_sqpoll.io_uring.sq_thread_idle = 10;
    if (!valid_sqpoll.validate().empty()) {
        return fail("SQPOLL with a non-zero idle time should be valid");
    }

    auto oversized_fixed_buffer_pool = ExperimentConfig{};
    oversized_fixed_buffer_pool.io_uring.fixed_buffers = true;
    oversized_fixed_buffer_pool.server.max_connections =
        static_cast<std::uint32_t>(std::numeric_limits<std::uint16_t>::max()) + 2U;
    if (oversized_fixed_buffer_pool.validate().empty()) {
        return fail("fixed buffer pools exceeding the buffer index range should be rejected");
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

    auto invalid_http_buffer = ExperimentConfig{};
    invalid_http_buffer.server.protocol = latency_lab::config::ServerProtocol::http;
    invalid_http_buffer.server.buffer_size = 127;
    if (invalid_http_buffer.validate().empty()) {
        return fail("HTTP mode should reject buffers smaller than the response header");
    }

    auto oversized_http_body = ExperimentConfig{};
    oversized_http_body.server.protocol = latency_lab::config::ServerProtocol::http;
    oversized_http_body.server.buffer_size = 128;
    oversized_http_body.server.response_body_size = 1;
    if (oversized_http_body.validate().empty()) {
        return fail("HTTP response body should fit in the per-client buffer");
    }

    auto body_without_http = ExperimentConfig{};
    body_without_http.server.response_body_size = 1;
    if (body_without_http.validate().empty()) {
        return fail("HTTP response body size should require HTTP protocol");
    }

    auto enabled_xdp = ExperimentConfig{};
    enabled_xdp.xdp.enabled = true;
    enabled_xdp.xdp.interface_name = "eth0";
    enabled_xdp.xdp.attach_mode = latency_lab::config::XdpAttachMode::native;
    enabled_xdp.xdp.port_rules.push_back({9000, latency_lab::config::XdpAction::pass});
    enabled_xdp.xdp.ip_rules.push_back({"192.0.2.10", latency_lab::config::XdpAction::drop});
    if (!enabled_xdp.validate().empty()) {
        return fail("valid XDP interface and filter rules should be accepted");
    }

    auto hardware_xdp = enabled_xdp;
    hardware_xdp.xdp.attach_mode = latency_lab::config::XdpAttachMode::hardware;
    if (!hardware_xdp.validate().empty()) {
        return fail("hardware XDP mode should be accepted as an explicit attach mode");
    }

    auto xdp_without_interface = ExperimentConfig{};
    xdp_without_interface.xdp.enabled = true;
    if (xdp_without_interface.validate().empty()) {
        return fail("enabled XDP without an interface should be rejected");
    }

    auto xdp_invalid_port = enabled_xdp;
    xdp_invalid_port.xdp.port_rules.front().port = 0;
    if (xdp_invalid_port.validate().empty()) {
        return fail("XDP port zero should be rejected");
    }

    auto xdp_invalid_ip = enabled_xdp;
    xdp_invalid_ip.xdp.ip_rules.front().address = "192.0.2.256";
    if (xdp_invalid_ip.validate().empty()) {
        return fail("invalid XDP IPv4 addresses should be rejected");
    }

    auto xdp_duplicate_port = enabled_xdp;
    xdp_duplicate_port.xdp.port_rules.push_back({9000, latency_lab::config::XdpAction::drop});
    if (xdp_duplicate_port.validate().empty()) {
        return fail("duplicate XDP port rules should be rejected");
    }

    auto xdp_rules_without_enable = ExperimentConfig{};
    xdp_rules_without_enable.xdp.port_rules.push_back({9000, latency_lab::config::XdpAction::pass});
    if (xdp_rules_without_enable.validate().empty()) {
        return fail("XDP rules without enabling XDP should be rejected");
    }

    auto xdp_mode_without_enable = ExperimentConfig{};
    xdp_mode_without_enable.xdp.attach_mode = latency_lab::config::XdpAttachMode::hardware;
    if (xdp_mode_without_enable.validate().empty()) {
        return fail("an XDP attach mode without enabling XDP should be rejected");
    }

    return 0;
}
