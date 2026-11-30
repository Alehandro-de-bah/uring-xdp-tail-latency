#include "latency_lab/config/experiment_config.hpp"

#include <charconv>
#include <limits>

namespace latency_lab::config {
namespace {

bool parse_ipv4_address(const std::string& address, std::uint32_t& result) {
    result = 0;
    std::size_t start = 0;
    for (unsigned int octet_index = 0; octet_index < 4; ++octet_index) {
        const auto end = address.find('.', start);
        if ((octet_index < 3 && end == std::string::npos) ||
            (octet_index == 3 && end != std::string::npos)) {
            return false;
        }

        const auto octet_end = end == std::string::npos ? address.size() : end;
        unsigned int octet = 0;
        const auto* first = address.data() + start;
        const auto* last = address.data() + octet_end;
        const auto [parsed_end, error] = std::from_chars(first, last, octet);
        if (error != std::errc{} || parsed_end != last || octet > 255) {
            return false;
        }

        result = (result << 8U) | octet;
        start = octet_end + 1;
    }

    return start == address.size() + 1;
}

bool is_valid_action(XdpAction action) {
    return action == XdpAction::pass || action == XdpAction::drop;
}

} // namespace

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

    if (xdp.enabled) {
        if (xdp.interface_name.empty()) {
            errors.emplace_back("XDP requires a network interface name");
        } else if (xdp.interface_name.size() > 15) {
            errors.emplace_back("XDP interface name must not exceed 15 characters");
        }
        if (xdp.attach_mode != XdpAttachMode::generic &&
            xdp.attach_mode != XdpAttachMode::native &&
            xdp.attach_mode != XdpAttachMode::hardware) {
            errors.emplace_back("XDP attach mode must be generic, native, or hardware");
        }
        if (xdp.port_rules.size() > 256) {
            errors.emplace_back("XDP supports at most 256 port rules");
        }
        if (xdp.ip_rules.size() > 256) {
            errors.emplace_back("XDP supports at most 256 IP rules");
        }

        for (std::size_t index = 0; index < xdp.port_rules.size(); ++index) {
            const auto& rule = xdp.port_rules[index];
            if (rule.port == 0) {
                errors.emplace_back("XDP port rules must use ports between 1 and 65535");
            }
            if (!is_valid_action(rule.action)) {
                errors.emplace_back("XDP port rule action must be pass or drop");
            }
            for (std::size_t previous = 0; previous < index; ++previous) {
                if (xdp.port_rules[previous].port == rule.port) {
                    errors.emplace_back("XDP port rules must not contain duplicate ports");
                    break;
                }
            }
        }

        for (std::size_t index = 0; index < xdp.ip_rules.size(); ++index) {
            const auto& rule = xdp.ip_rules[index];
            std::uint32_t parsed_address = 0;
            const bool valid_address = parse_ipv4_address(rule.address, parsed_address);
            if (!valid_address) {
                errors.emplace_back("XDP IP rules must use valid IPv4 addresses");
            }
            if (!is_valid_action(rule.action)) {
                errors.emplace_back("XDP IP rule action must be pass or drop");
            }
            for (std::size_t previous = 0; previous < index; ++previous) {
                std::uint32_t previous_address = 0;
                if (valid_address &&
                    parse_ipv4_address(xdp.ip_rules[previous].address, previous_address) &&
                    previous_address == parsed_address) {
                    errors.emplace_back("XDP IP rules must not contain duplicate addresses");
                    break;
                }
            }
        }
    } else if (!xdp.interface_name.empty() || !xdp.port_rules.empty() || !xdp.ip_rules.empty() ||
               xdp.attach_mode != XdpAttachMode::generic) {
        errors.emplace_back("XDP options require XDP to be enabled");
    }

    return errors;
}

} // namespace latency_lab::config
