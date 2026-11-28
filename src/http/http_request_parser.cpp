#include "latency_lab/http/http_request_parser.hpp"

#include <charconv>
#include <string_view>
#include <system_error>

namespace latency_lab::http {
namespace {

char ascii_lower(char character) {
    if (character >= 'A' && character <= 'Z') {
        return static_cast<char>(character - 'A' + 'a');
    }
    return character;
}

bool equals_ignore_ascii_case(std::string_view left, std::string_view right) {
    if (left.size() != right.size()) {
        return false;
    }
    for (std::size_t index = 0; index < left.size(); ++index) {
        if (ascii_lower(left[index]) != ascii_lower(right[index])) {
            return false;
        }
    }
    return true;
}

std::string_view trim_http_whitespace(std::string_view value) {
    while (!value.empty() && (value.front() == ' ' || value.front() == '\t')) {
        value.remove_prefix(1);
    }
    while (!value.empty() && (value.back() == ' ' || value.back() == '\t')) {
        value.remove_suffix(1);
    }
    return value;
}

bool contains_http_token(std::string_view value, std::string_view token) {
    while (!value.empty()) {
        const auto separator = value.find(',');
        const auto part = trim_http_whitespace(value.substr(0, separator));
        if (equals_ignore_ascii_case(part, token)) {
            return true;
        }
        if (separator == std::string_view::npos) {
            break;
        }
        value.remove_prefix(separator + 1);
    }
    return false;
}

} // namespace

HttpRequest parse_http_request(const char* buffer, std::size_t buffered_bytes,
                               std::size_t buffer_capacity) {
    const std::string_view input(buffer, buffered_bytes);
    const auto headers_end = input.find("\r\n\r\n");
    if (headers_end == std::string_view::npos) {
        return {buffered_bytes == buffer_capacity ? HttpParseStatus::invalid
                                                  : HttpParseStatus::incomplete};
    }

    const auto request_line_end = input.find("\r\n");
    if (request_line_end == std::string_view::npos || request_line_end > headers_end) {
        return {HttpParseStatus::invalid};
    }

    const auto request_line = input.substr(0, request_line_end);
    const auto first_space = request_line.find(' ');
    const auto second_space = first_space == std::string_view::npos
                                  ? std::string_view::npos
                                  : request_line.find(' ', first_space + 1);
    if (first_space == 0 || first_space == std::string_view::npos ||
        second_space == std::string_view::npos || second_space == first_space + 1 ||
        second_space + 1 >= request_line.size()) {
        return {HttpParseStatus::invalid};
    }

    const auto version = request_line.substr(second_space + 1);
    const bool is_http_10 = version == "HTTP/1.0";
    if (!is_http_10 && version != "HTTP/1.1") {
        return {HttpParseStatus::invalid};
    }

    bool has_content_length = false;
    std::size_t content_length = 0;
    bool connection_close = false;
    bool connection_keep_alive = false;
    std::size_t line_start = request_line_end + 2;
    while (line_start < headers_end) {
        const auto line_end = input.find("\r\n", line_start);
        if (line_end == std::string_view::npos || line_end > headers_end) {
            return {HttpParseStatus::invalid};
        }
        const auto line = input.substr(line_start, line_end - line_start);
        const auto colon = line.find(':');
        if (colon == std::string_view::npos || colon == 0) {
            return {HttpParseStatus::invalid};
        }

        const auto name = line.substr(0, colon);
        const auto value = trim_http_whitespace(line.substr(colon + 1));
        if (equals_ignore_ascii_case(name, "content-length")) {
            if (has_content_length || value.empty()) {
                return {HttpParseStatus::invalid};
            }
            const auto [end, error] =
                std::from_chars(value.data(), value.data() + value.size(), content_length);
            if (error != std::errc{} || end != value.data() + value.size()) {
                return {HttpParseStatus::invalid};
            }
            has_content_length = true;
        } else if (equals_ignore_ascii_case(name, "transfer-encoding")) {
            return {HttpParseStatus::invalid};
        } else if (equals_ignore_ascii_case(name, "connection")) {
            connection_close = connection_close || contains_http_token(value, "close");
            connection_keep_alive =
                connection_keep_alive || contains_http_token(value, "keep-alive");
        }
        line_start = line_end + 2;
    }

    const auto body_start = headers_end + 4;
    if (content_length > buffer_capacity - body_start) {
        return {HttpParseStatus::invalid};
    }
    const auto request_size = body_start + content_length;
    if (buffered_bytes < request_size) {
        return {HttpParseStatus::incomplete};
    }
    return {HttpParseStatus::complete, request_size,
            connection_close || (is_http_10 && !connection_keep_alive)};
}

} // namespace latency_lab::http
