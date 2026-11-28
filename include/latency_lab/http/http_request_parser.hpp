#pragma once

#include <cstddef>

namespace latency_lab::http {

enum class HttpParseStatus { incomplete, complete, invalid };

struct HttpRequest {
    HttpParseStatus status{HttpParseStatus::incomplete};
    std::size_t size{0};
    bool close_connection{false};
};

[[nodiscard]] HttpRequest parse_http_request(const char* buffer, std::size_t buffered_bytes,
                                             std::size_t buffer_capacity);

} // namespace latency_lab::http
