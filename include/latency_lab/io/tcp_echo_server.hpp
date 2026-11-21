#pragma once

#include "latency_lab/config/experiment_config.hpp"

namespace latency_lab::io {

void run_tcp_echo_server(const config::ExperimentConfig& config);

} // namespace latency_lab::io
