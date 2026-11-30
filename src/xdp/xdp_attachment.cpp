#include "latency_lab/xdp/xdp_attachment.hpp"

#include <arpa/inet.h>
#include <linux/if_link.h>
#include <net/if.h>

#include <bpf/bpf.h>
#include <bpf/libbpf.h>

#include <array>
#include <cerrno>
#include <cstdint>
#include <iostream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <vector>

#ifndef LATENCY_LAB_DEFAULT_XDP_OBJECT
#error "LATENCY_LAB_DEFAULT_XDP_OBJECT must be defined by CMake"
#endif

namespace latency_lab::xdp {
namespace {

constexpr std::uint32_t passed_counter = 0;
constexpr std::uint32_t dropped_counter = 1;
constexpr std::uint32_t aborted_counter = 2;

std::uint32_t kernel_action(config::XdpAction action) {
    return action == config::XdpAction::pass ? XDP_PASS : XDP_DROP;
}

void update_map(int map_fd, const void* key, const void* value, const char* map_name) {
    if (bpf_map_update_elem(map_fd, key, value, BPF_ANY) != 0) {
        throw std::system_error(errno, std::generic_category(),
                                std::string("update XDP map ") + map_name);
    }
}

} // namespace

struct XdpAttachment::State {
    ~State() {
        if (object != nullptr) {
            bpf_object__close(object);
        }
    }

    bpf_object* object{nullptr};
    int interface_index{0};
    int program_fd{-1};
    int counter_map_fd{-1};
    std::uint32_t attach_flags{0};
    bool attached{false};
};

XdpAttachment::XdpAttachment(const config::XdpConfig& config) : state_(std::make_unique<State>()) {
    state_->interface_index = static_cast<int>(if_nametoindex(config.interface_name.c_str()));
    if (state_->interface_index == 0) {
        throw std::runtime_error("unknown XDP network interface: " + config.interface_name);
    }

    switch (config.attach_mode) {
    case config::XdpAttachMode::generic:
        state_->attach_flags = XDP_FLAGS_SKB_MODE;
        break;
    case config::XdpAttachMode::native:
        state_->attach_flags = XDP_FLAGS_DRV_MODE;
        break;
    case config::XdpAttachMode::hardware:
        state_->attach_flags = XDP_FLAGS_HW_MODE;
        break;
    default:
        throw std::invalid_argument("invalid XDP attach mode");
    }

    state_->object = bpf_object__open_file(LATENCY_LAB_DEFAULT_XDP_OBJECT, nullptr);
    const long open_error = libbpf_get_error(state_->object);
    if (open_error != 0) {
        state_->object = nullptr;
        throw std::system_error(static_cast<int>(-open_error), std::generic_category(),
                                "open XDP BPF object");
    }
    if (const int result = bpf_object__load(state_->object); result != 0) {
        throw std::system_error(-result, std::generic_category(), "load XDP BPF object");
    }

    auto* program = bpf_object__find_program_by_name(state_->object, "xdp_port_filter");
    if (program == nullptr) {
        throw std::runtime_error("XDP BPF object does not contain xdp_port_filter");
    }
    state_->program_fd = bpf_program__fd(program);
    if (state_->program_fd < 0) {
        throw std::runtime_error("XDP BPF program has no file descriptor");
    }

    const int port_map_fd = bpf_object__find_map_fd_by_name(state_->object, "port_rules");
    const int ip_map_fd = bpf_object__find_map_fd_by_name(state_->object, "ip_rules");
    state_->counter_map_fd = bpf_object__find_map_fd_by_name(state_->object, "packet_counters");
    if (port_map_fd < 0 || ip_map_fd < 0 || state_->counter_map_fd < 0) {
        throw std::runtime_error("XDP BPF object is missing a required map");
    }

    for (const auto& rule : config.port_rules) {
        const std::uint32_t action = kernel_action(rule.action);
        update_map(port_map_fd, &rule.port, &action, "port_rules");
    }

    for (const auto& rule : config.ip_rules) {
        in_addr address{};
        if (inet_pton(AF_INET, rule.address.c_str(), &address) != 1) {
            throw std::invalid_argument("invalid XDP IPv4 address: " + rule.address);
        }
        const std::uint32_t action = kernel_action(rule.action);
        update_map(ip_map_fd, &address.s_addr, &action, "ip_rules");
    }

    bpf_xdp_attach_opts options{};
    options.sz = sizeof(options);
    options.old_prog_fd = -1;
    const int result = bpf_xdp_attach(state_->interface_index, state_->program_fd,
                                      state_->attach_flags | XDP_FLAGS_UPDATE_IF_NOEXIST, &options);
    if (result != 0) {
        throw std::system_error(-result, std::generic_category(), "attach XDP program");
    }
    state_->attached = true;
}

XdpAttachment::~XdpAttachment() {
    if (state_ && state_->attached) {
        try {
            detach();
        } catch (const std::exception& error) {
            std::cerr << "Failed to detach XDP program: " << error.what() << '\n';
        }
    }
}

void XdpAttachment::print_counters() const {
    const int cpu_count = libbpf_num_possible_cpus();
    if (cpu_count <= 0) {
        throw std::system_error(cpu_count < 0 ? -cpu_count : EIO, std::generic_category(),
                                "read possible CPU count for XDP counters");
    }

    std::vector<std::uint64_t> per_cpu_values(static_cast<std::size_t>(cpu_count));
    const auto read_counter = [this, &per_cpu_values](std::uint32_t key) {
        if (bpf_map_lookup_elem(state_->counter_map_fd, &key, per_cpu_values.data()) != 0) {
            throw std::system_error(errno, std::generic_category(), "read XDP packet counters");
        }
        std::uint64_t total = 0;
        for (const auto value : per_cpu_values) {
            total += value;
        }
        return total;
    };

    const std::array<std::uint64_t, 3> counters{
        read_counter(passed_counter),
        read_counter(dropped_counter),
        read_counter(aborted_counter),
    };
    std::cout << "XDP counters: passed=" << counters[0] << " dropped=" << counters[1]
              << " aborted=" << counters[2] << '\n';
}

void XdpAttachment::detach() {
    if (!state_->attached) {
        return;
    }

    bpf_xdp_attach_opts options{};
    options.sz = sizeof(options);
    options.old_prog_fd = state_->program_fd;
    const int result = bpf_xdp_detach(state_->interface_index, state_->attach_flags, &options);
    if (result != 0) {
        throw std::system_error(-result, std::generic_category(), "detach XDP program");
    }
    state_->attached = false;
}

} // namespace latency_lab::xdp
