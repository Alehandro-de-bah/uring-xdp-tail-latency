#include "latency_lab/http/http_request_parser.hpp"

#include <iostream>
#include <string>

namespace {

int fail(const char* message) {
    std::cerr << message << '\n';
    return 1;
}

} // namespace

int main() {
    using latency_lab::http::HttpParseStatus;
    using latency_lab::http::parse_http_request;

    const std::string request =
        "POST / HTTP/1.1\r\nContent-Length: 4\r\nConnection: close\r\n\r\ndata";
    const auto parsed = parse_http_request(request.data(), request.size(), request.size());
    if (parsed.status != HttpParseStatus::complete || parsed.size != request.size() ||
        !parsed.close_connection) {
        return fail("valid HTTP request should be parsed as complete");
    }

    const auto incomplete = parse_http_request(request.data(), request.size() - 1, request.size());
    if (incomplete.status != HttpParseStatus::incomplete) {
        return fail("request with an incomplete body should remain incomplete");
    }

    const std::string unsupported = "POST / HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n";
    const auto invalid =
        parse_http_request(unsupported.data(), unsupported.size(), unsupported.size());
    if (invalid.status != HttpParseStatus::invalid) {
        return fail("Transfer-Encoding request should be rejected");
    }

    return 0;
}
