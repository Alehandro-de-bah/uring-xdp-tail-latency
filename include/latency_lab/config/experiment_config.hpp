#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace latency_lab::config {

struct IoUringConfig {
    std::uint32_t queue_depth{256};
    std::uint32_t batch_size{32};
    bool sqpoll{false};
    std::uint32_t sq_thread_idle{0};
    bool fixed_buffers{false};
    bool fixed_files{false};
};

enum class ServerProtocol { echo, http };

enum class XdpAttachMode { generic, native, hardware };
enum class XdpAction { pass, drop };

struct XdpPortRule {
    std::uint16_t port{};
    XdpAction action{XdpAction::pass};
};

struct XdpIpRule {
    std::string address;
    XdpAction action{XdpAction::pass};
};

struct XdpConfig {
    bool enabled{false};
    std::string interface_name;
    XdpAttachMode attach_mode{XdpAttachMode::generic};
    std::vector<XdpPortRule> port_rules;
    std::vector<XdpIpRule> ip_rules;
};

struct ServerConfig {
    std::string bind_address{"127.0.0.1"};
    std::uint16_t port{9000};
    std::uint32_t max_connections{256};
    std::uint32_t buffer_size{16 * 1024};
    ServerProtocol protocol{ServerProtocol::echo};
    std::uint32_t response_body_size{0};
};

struct ExperimentConfig {
    IoUringConfig io_uring{};
    ServerConfig server{};
    XdpConfig xdp{};
    std::uint32_t warmup_seconds{2};
    std::uint32_t measurement_seconds{10};

    [[nodiscard]] std::vector<std::string> validate() const;
};

} // namespace latency_lab::config
