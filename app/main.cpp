#include "latency_lab/config/experiment_config.hpp"

#include <iostream>

int main() {
    const latency_lab::config::ExperimentConfig config{};
    const auto errors = config.validate();

    if (!errors.empty()) {
        for (const auto& error : errors) {
            std::cerr << "Configuration error: " << error << '\n';
        }
        return 1;
    }

    std::cout << "Configuration is valid.\n"
              << "io_uring queue depth: " << config.io_uring.queue_depth << '\n'
              << "io_uring batch size: " << config.io_uring.batch_size << '\n'
              << "warm-up: " << config.warmup_seconds << " s\n"
              << "measurement: " << config.measurement_seconds << " s\n"
              << "Experiment runtime is not implemented yet.\n";
    return 0;
}
