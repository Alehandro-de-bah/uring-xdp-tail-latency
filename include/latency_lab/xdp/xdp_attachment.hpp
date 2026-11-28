#pragma once

#include "latency_lab/config/experiment_config.hpp"

#include <memory>

namespace latency_lab::xdp {

class XdpAttachment {
  public:
    explicit XdpAttachment(const config::XdpConfig& config);
    ~XdpAttachment();

    XdpAttachment(const XdpAttachment&) = delete;
    XdpAttachment& operator=(const XdpAttachment&) = delete;

    void print_counters() const;
    void detach();

  private:
    struct State;
    std::unique_ptr<State> state_;
};

} // namespace latency_lab::xdp
