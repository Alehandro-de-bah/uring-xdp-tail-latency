#include "latency_lab/config/experiment_config.hpp"

#ifdef LATENCY_LAB_HAS_LINUX_NETWORK_TOOLS
#include "latency_lab/benchmark/tcp_benchmark.hpp"
#endif

#ifdef LATENCY_LAB_HAS_IO_URING
#include "latency_lab/io/tcp_echo_server.hpp"
#endif

#include <charconv>
#include <cstdint>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>

namespace {

void print_usage(std::ostream& output) {
    output << "Usage: latency_lab serve [options]\n"
           << "Options:\n"
           << "  --bind ADDRESS       IPv4 address to bind (default: 127.0.0.1)\n"
           << "  --port PORT          TCP port (default: 9000)\n"
           << "  --queue-depth N      io_uring queue depth (default: 256)\n"
           << "  --batch-size N       SQEs to submit / CQEs to process per batch (default: 32)\n"
           << "  --sqpoll             Enable the io_uring SQPOLL kernel thread\n"
           << "  --sq-thread-idle N   SQPOLL idle time in milliseconds (default: 0)\n"
           << "  --fixed-buffers      Register per-client buffers with io_uring\n"
           << "  --fixed-files        Register listener and client files with io_uring\n"
           << "  --max-connections N  Maximum concurrent clients (default: 256)\n"
           << "  --buffer-size N      Per-client buffer in bytes (default: 16384)\n"
           << "  --protocol NAME      Server protocol: echo or http (default: echo)\n"
           << "  --response-body-size N  HTTP response body size in bytes (default: 0)\n"
           << "  --xdp                Enable the optional eBPF/XDP backend\n"
           << "  --xdp-interface NAME Network interface for XDP\n"
           << "  --xdp-mode MODE      XDP attach mode: generic, native, or hardware (default: generic)\n"
           << "  --xdp-port RULE      Port rule PORT:pass|drop; may be repeated\n"
           << "  --xdp-ip RULE        IPv4 rule ADDRESS:pass|drop; may be repeated\n"
           << "\n"
           << "Usage: latency_lab bench [options]\n"
           << "Options:\n"
           << "  --host ADDRESS       Server IPv4 address (default: 127.0.0.1)\n"
           << "  --port PORT          Server TCP port (default: 9000)\n"
           << "  --warmup-seconds N   Warm-up time (default: 2)\n"
           << "  --duration-seconds N Measurement time (default: 10)\n"
           << "  --payload-size N     Request size in bytes (default: 64)\n"
           << "  --output FILE        CSV output path (default: results/latency.csv)\n"
           << "  --help               Show this help\n";
}

template <typename Integer> Integer parse_integer(std::string_view value, const char* option) {
    Integer result{};
    const auto [end, error] = std::from_chars(value.data(), value.data() + value.size(), result);
    if (error != std::errc{} || end != value.data() + value.size()) {
        throw std::invalid_argument(std::string("invalid value for ") + option);
    }
    return result;
}

latency_lab::config::XdpAction parse_xdp_action(std::string_view value, const char* option) {
    if (value == "pass") {
        return latency_lab::config::XdpAction::pass;
    }
    if (value == "drop") {
        return latency_lab::config::XdpAction::drop;
    }
    throw std::invalid_argument(std::string("invalid action for ") + option +
                                "; expected pass or drop");
}

std::pair<std::string_view, latency_lab::config::XdpAction> parse_xdp_rule(std::string_view value,
                                                                           const char* option) {
    const auto separator = value.find(':');
    if (separator == std::string_view::npos || separator == 0 || separator + 1 == value.size()) {
        throw std::invalid_argument(std::string("invalid rule for ") + option +
                                    "; expected VALUE:pass|drop");
    }
    return {value.substr(0, separator), parse_xdp_action(value.substr(separator + 1), option)};
}

latency_lab::config::ExperimentConfig parse_arguments(int argc, char* argv[]) {
    latency_lab::config::ExperimentConfig config;

    for (int index = 2; index < argc; ++index) {
        const std::string_view option(argv[index]);
        if (option == "--sqpoll") {
            config.io_uring.sqpoll = true;
            continue;
        }
        if (option == "--fixed-buffers") {
            config.io_uring.fixed_buffers = true;
            continue;
        }
        if (option == "--fixed-files") {
            config.io_uring.fixed_files = true;
            continue;
        }
        if (option == "--xdp") {
            config.xdp.enabled = true;
            continue;
        }

        if (index + 1 >= argc) {
            throw std::invalid_argument(std::string("missing value for ") + std::string(option));
        }

        const std::string_view value(argv[++index]);
        if (option == "--bind") {
            config.server.bind_address = value;
        } else if (option == "--port") {
            const auto port = parse_integer<std::uint32_t>(value, "--port");
            if (port == 0 || port > UINT16_MAX) {
                throw std::invalid_argument("--port must be between 1 and 65535");
            }
            config.server.port = static_cast<std::uint16_t>(port);
        } else if (option == "--queue-depth") {
            config.io_uring.queue_depth = parse_integer<std::uint32_t>(value, "--queue-depth");
        } else if (option == "--batch-size") {
            config.io_uring.batch_size = parse_integer<std::uint32_t>(value, "--batch-size");
        } else if (option == "--sq-thread-idle") {
            config.io_uring.sq_thread_idle =
                parse_integer<std::uint32_t>(value, "--sq-thread-idle");
        } else if (option == "--max-connections") {
            config.server.max_connections =
                parse_integer<std::uint32_t>(value, "--max-connections");
        } else if (option == "--buffer-size") {
            config.server.buffer_size = parse_integer<std::uint32_t>(value, "--buffer-size");
        } else if (option == "--protocol") {
            if (value == "echo") {
                config.server.protocol = latency_lab::config::ServerProtocol::echo;
            } else if (value == "http") {
                config.server.protocol = latency_lab::config::ServerProtocol::http;
            } else {
                throw std::invalid_argument("--protocol must be either echo or http");
            }
        } else if (option == "--response-body-size") {
            config.server.response_body_size =
                parse_integer<std::uint32_t>(value, "--response-body-size");
        } else if (option == "--xdp-interface") {
            config.xdp.interface_name = value;
        } else if (option == "--xdp-mode") {
            if (value == "generic") {
                config.xdp.attach_mode = latency_lab::config::XdpAttachMode::generic;
            } else if (value == "native") {
                config.xdp.attach_mode = latency_lab::config::XdpAttachMode::native;
            } else if (value == "hardware") {
                config.xdp.attach_mode = latency_lab::config::XdpAttachMode::hardware;
            } else {
                throw std::invalid_argument(
                    "--xdp-mode must be generic, native, or hardware");
            }
        } else if (option == "--xdp-port") {
            const auto [port_text, action] = parse_xdp_rule(value, "--xdp-port");
            const auto port = parse_integer<std::uint32_t>(port_text, "--xdp-port");
            if (port == 0 || port > UINT16_MAX) {
                throw std::invalid_argument("--xdp-port must be between 1 and 65535");
            }
            config.xdp.port_rules.push_back({static_cast<std::uint16_t>(port), action});
        } else if (option == "--xdp-ip") {
            const auto [address, action] = parse_xdp_rule(value, "--xdp-ip");
            config.xdp.ip_rules.push_back({std::string(address), action});
        } else {
            throw std::invalid_argument(std::string("unknown option: ") + std::string(option));
        }
    }

    return config;
}

latency_lab::benchmark::TcpBenchmarkConfig parse_benchmark_arguments(int argc, char* argv[]) {
    latency_lab::benchmark::TcpBenchmarkConfig config;

    for (int index = 2; index < argc; ++index) {
        const std::string_view option(argv[index]);
        if (index + 1 >= argc) {
            throw std::invalid_argument(std::string("missing value for ") + std::string(option));
        }

        const std::string_view value(argv[++index]);
        if (option == "--host") {
            config.host = value;
        } else if (option == "--port") {
            const auto port = parse_integer<std::uint32_t>(value, "--port");
            if (port == 0 || port > UINT16_MAX) {
                throw std::invalid_argument("--port must be between 1 and 65535");
            }
            config.port = static_cast<std::uint16_t>(port);
        } else if (option == "--warmup-seconds") {
            config.warmup_seconds = parse_integer<std::uint32_t>(value, "--warmup-seconds");
        } else if (option == "--duration-seconds") {
            config.duration_seconds = parse_integer<std::uint32_t>(value, "--duration-seconds");
        } else if (option == "--payload-size") {
            config.payload_size = parse_integer<std::uint32_t>(value, "--payload-size");
        } else if (option == "--output") {
            config.output_path = value;
        } else {
            throw std::invalid_argument(std::string("unknown option: ") + std::string(option));
        }
    }

    return config;
}

} // namespace

int main(int argc, char* argv[]) {
    if (argc < 2 || std::string_view(argv[1]) == "--help") {
        print_usage(argc < 2 ? std::cerr : std::cout);
        return argc < 2 ? 2 : 0;
    }
    const std::string_view command(argv[1]);
    if (command != "serve" && command != "bench") {
        std::cerr << "Unknown command: " << argv[1] << '\n';
        print_usage(std::cerr);
        return 2;
    }
    for (int index = 2; index < argc; ++index) {
        if (std::string_view(argv[index]) == "--help") {
            print_usage(std::cout);
            return 0;
        }
    }

    try {
        if (command == "bench") {
#ifdef LATENCY_LAB_HAS_LINUX_NETWORK_TOOLS
            const auto config = parse_benchmark_arguments(argc, argv);
            const auto validation_error = config.validate();
            if (!validation_error.empty()) {
                std::cerr << "Configuration error: " << validation_error << '\n';
                return 2;
            }
            latency_lab::benchmark::run_tcp_benchmark(config);
            return 0;
#else
            std::cerr << "This build does not include Linux network tools.\n";
            return 1;
#endif
        }

        const auto config = parse_arguments(argc, argv);
        const auto config_errors = config.validate();
        if (!config_errors.empty()) {
            for (const auto& error : config_errors) {
                std::cerr << "Configuration error: " << error << '\n';
            }
            return 2;
        }
#ifdef LATENCY_LAB_HAS_IO_URING
        latency_lab::io::run_tcp_echo_server(config);
        return 0;
#else
        std::cerr << "This build does not include the Linux io_uring backend.\n";
        return 1;
#endif
    } catch (const std::exception& error) {
        std::cerr << "Error: " << error.what() << '\n';
        return 1;
    }
}
