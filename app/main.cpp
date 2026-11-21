#include "latency_lab/config/experiment_config.hpp"

#ifdef LATENCY_LAB_HAS_IO_URING
#include "latency_lab/io/tcp_echo_server.hpp"
#endif

#include <charconv>
#include <cstdint>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>

namespace {

void print_usage(std::ostream& output) {
    output << "Usage: latency_lab serve [options]\n"
           << "Options:\n"
           << "  --bind ADDRESS       IPv4 address to bind (default: 127.0.0.1)\n"
           << "  --port PORT          TCP port (default: 9000)\n"
           << "  --queue-depth N      io_uring queue depth (default: 256)\n"
           << "  --max-connections N  Maximum concurrent clients (default: 256)\n"
           << "  --buffer-size N      Per-client buffer in bytes (default: 16384)\n"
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

latency_lab::config::ExperimentConfig parse_arguments(int argc, char* argv[]) {
    latency_lab::config::ExperimentConfig config;

    for (int index = 2; index < argc; ++index) {
        const std::string_view option(argv[index]);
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
        } else if (option == "--max-connections") {
            config.server.max_connections =
                parse_integer<std::uint32_t>(value, "--max-connections");
        } else if (option == "--buffer-size") {
            config.server.buffer_size = parse_integer<std::uint32_t>(value, "--buffer-size");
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
    if (std::string_view(argv[1]) != "serve") {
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
