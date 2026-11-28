#include "latency_lab/io/tcp_echo_server.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <unistd.h>

#include <liburing.h>

#include <algorithm>
#include <cerrno>
#include <charconv>
#include <csignal>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <unordered_map>
#include <vector>

namespace latency_lab::io {
namespace {

volatile std::sig_atomic_t stop_requested = 0;

void handle_stop_signal(int) {
    stop_requested = 1;
}

class SignalHandlers {
  public:
    explicit SignalHandlers(bool ignore_sigpipe) : ignore_sigpipe_(ignore_sigpipe) {
        struct sigaction action {};
        action.sa_handler = handle_stop_signal;
        sigemptyset(&action.sa_mask);
        action.sa_flags = 0;

        if (sigaction(SIGINT, &action, &old_interrupt_) != 0) {
            throw std::system_error(errno, std::generic_category(), "install SIGINT handler");
        }

        if (sigaction(SIGTERM, &action, &old_terminate_) != 0) {
            const int error = errno;
            sigaction(SIGINT, &old_interrupt_, nullptr);
            throw std::system_error(error, std::generic_category(), "install SIGTERM handler");
        }

        if (ignore_sigpipe_) {
            struct sigaction ignore_action {};
            ignore_action.sa_handler = SIG_IGN;
            sigemptyset(&ignore_action.sa_mask);
            if (sigaction(SIGPIPE, &ignore_action, &old_pipe_) != 0) {
                const int error = errno;
                sigaction(SIGINT, &old_interrupt_, nullptr);
                sigaction(SIGTERM, &old_terminate_, nullptr);
                throw std::system_error(error, std::generic_category(), "ignore SIGPIPE");
            }
        }

        stop_requested = 0;
        active_ = true;
    }

    ~SignalHandlers() {
        if (active_) {
            sigaction(SIGINT, &old_interrupt_, nullptr);
            sigaction(SIGTERM, &old_terminate_, nullptr);
            if (ignore_sigpipe_) {
                sigaction(SIGPIPE, &old_pipe_, nullptr);
            }
        }
    }

    SignalHandlers(const SignalHandlers&) = delete;
    SignalHandlers& operator=(const SignalHandlers&) = delete;

  private:
    struct sigaction old_interrupt_ {};
    struct sigaction old_terminate_ {};
    struct sigaction old_pipe_ {};
    bool ignore_sigpipe_;
    bool active_{false};
};

class FileDescriptor {
  public:
    explicit FileDescriptor(int value = -1) noexcept : value_(value) {}
    ~FileDescriptor() {
        reset();
    }

    FileDescriptor(const FileDescriptor&) = delete;
    FileDescriptor& operator=(const FileDescriptor&) = delete;

    [[nodiscard]] int get() const noexcept {
        return value_;
    }

    [[nodiscard]] int release() noexcept {
        const int value = value_;
        value_ = -1;
        return value;
    }

    void reset(int value = -1) noexcept {
        if (value_ >= 0) {
            close(value_);
        }
        value_ = value;
    }

  private:
    int value_;
};

enum class OperationKind { accept, receive, send };

enum class HttpParseStatus { incomplete, complete, invalid };

struct HttpRequest {
    HttpParseStatus status{HttpParseStatus::incomplete};
    std::size_t size{0};
    bool close_connection{false};
};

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

struct Client;

struct Operation {
    OperationKind kind;
    Client* client{nullptr};
    sockaddr_storage address{};
    socklen_t address_length{sizeof(address)};
};

struct Client {
    Client(int socket, std::size_t client_buffer_size, std::uint32_t client_resource_slot,
           char* registered_buffer, bool use_http_mode)
        : fd(socket), owned_buffer(registered_buffer == nullptr ? client_buffer_size : 0),
          buffer(registered_buffer == nullptr ? owned_buffer.data() : registered_buffer),
          buffer_size(client_buffer_size),
          buffer_index(static_cast<std::uint16_t>(client_resource_slot)),
          fixed_file_index(static_cast<int>(client_resource_slot + 1U)),
          resource_slot(client_resource_slot), http_mode(use_http_mode),
          pending_buffer(use_http_mode ? client_buffer_size : 0),
          receive{OperationKind::receive, this}, send{OperationKind::send, this} {}

    FileDescriptor fd;
    std::vector<char> owned_buffer;
    char* buffer;
    std::size_t buffer_size;
    std::uint16_t buffer_index;
    int fixed_file_index;
    std::uint32_t resource_slot;
    bool http_mode;
    std::vector<char> pending_buffer;
    std::size_t buffered_bytes{0};
    std::size_t pending_bytes{0};
    bool close_after_send{false};
    std::size_t bytes_to_send{0};
    std::size_t bytes_sent{0};
    Operation receive;
    Operation send;
};

class TcpEchoServer {
  public:
    explicit TcpEchoServer(const config::ExperimentConfig& config) : config_(config) {
        const auto errors = config_.validate();
        if (!errors.empty()) {
            throw std::invalid_argument(errors.front());
        }

        create_listener();
        io_uring_params parameters{};
        if (config_.io_uring.sqpoll) {
            parameters.flags = IORING_SETUP_SQPOLL;
            parameters.sq_thread_idle = config_.io_uring.sq_thread_idle;
        }

        const int result =
            io_uring_queue_init_params(config_.io_uring.queue_depth, &ring_, &parameters);
        if (result < 0) {
            throw std::system_error(-result, std::generic_category(), "initialize io_uring");
        }
        ring_initialized_ = true;

        try {
            initialize_client_slots();
            if (config_.io_uring.fixed_buffers) {
                register_fixed_buffers();
            }
            if (config_.io_uring.fixed_files) {
                register_fixed_files();
            }
        } catch (...) {
            io_uring_queue_exit(&ring_);
            ring_initialized_ = false;
            throw;
        }

        accept_.kind = OperationKind::accept;
    }

    ~TcpEchoServer() {
        if (ring_initialized_) {
            io_uring_queue_exit(&ring_);
        }
    }

    TcpEchoServer(const TcpEchoServer&) = delete;
    TcpEchoServer& operator=(const TcpEchoServer&) = delete;

    void run() {
        SignalHandlers signal_handlers(config_.io_uring.fixed_buffers);
        std::vector<io_uring_cqe*> completions(config_.io_uring.batch_size);
        submit_accept();

        std::cout << "Listening on " << config_.server.bind_address << ':' << bound_port_
                  << " (io_uring queue depth " << config_.io_uring.queue_depth << ")\n"
                  << "Press Ctrl-C to stop.\n"
                  << std::flush;

        while (stop_requested == 0) {
            submit_pending();

            unsigned completion_count = io_uring_peek_batch_cqe(
                &ring_, completions.data(), static_cast<unsigned>(completions.size()));
            if (completion_count == 0) {
                io_uring_cqe* completion = nullptr;
                const int result = io_uring_wait_cqe(&ring_, &completion);
                if (result == -EINTR && stop_requested != 0) {
                    break;
                }
                if (result < 0) {
                    throw std::system_error(-result, std::generic_category(),
                                            "wait for io_uring CQE");
                }

                completion_count = io_uring_peek_batch_cqe(
                    &ring_, completions.data(), static_cast<unsigned>(completions.size()));
                if (completion_count == 0) {
                    completions[0] = completion;
                    completion_count = 1;
                }
            }

            for (unsigned index = 0; index < completion_count; ++index) {
                auto* completion = completions[index];
                auto* operation = static_cast<Operation*>(io_uring_cqe_get_data(completion));
                if (operation == nullptr) {
                    throw std::runtime_error("io_uring completion has no associated operation");
                }
                handle_completion(*operation, completion->res);
            }
            io_uring_cq_advance(&ring_, completion_count);
        }
    }

  private:
    void initialize_client_slots() {
        if (!config_.io_uring.fixed_buffers && !config_.io_uring.fixed_files) {
            return;
        }

        free_client_slots_.reserve(config_.server.max_connections);
        for (std::size_t slot = config_.server.max_connections; slot > 0; --slot) {
            free_client_slots_.push_back(static_cast<std::uint32_t>(slot - 1));
        }
    }

    void register_fixed_buffers() {
        const auto connection_count = static_cast<std::size_t>(config_.server.max_connections);
        const auto buffer_size = static_cast<std::size_t>(config_.server.buffer_size);
        if (connection_count > fixed_buffer_storage_.max_size() / buffer_size) {
            throw std::length_error("fixed buffer pool size exceeds the supported allocation size");
        }

        fixed_buffer_storage_.resize(connection_count * buffer_size);
        std::vector<iovec> buffers(connection_count);
        for (std::size_t index = 0; index < connection_count; ++index) {
            buffers[index].iov_base = fixed_buffer_storage_.data() + (index * buffer_size);
            buffers[index].iov_len = buffer_size;
        }

        const int result = io_uring_register_buffers(&ring_, buffers.data(),
                                                     static_cast<unsigned>(buffers.size()));
        if (result < 0) {
            throw std::system_error(-result, std::generic_category(), "register io_uring buffers");
        }
    }

    void register_fixed_files() {
        const auto table_size = static_cast<std::size_t>(config_.server.max_connections) + 1;
        std::vector<int> files(table_size, -1);
        files[0] = listener_.get();
        const int result =
            io_uring_register_files(&ring_, files.data(), static_cast<unsigned>(files.size()));
        if (result < 0) {
            throw std::system_error(-result, std::generic_category(), "register io_uring files");
        }
    }

    std::uint32_t acquire_client_slot() {
        if (free_client_slots_.empty()) {
            throw std::runtime_error("no io_uring client resource slot is available");
        }
        const auto slot = free_client_slots_.back();
        free_client_slots_.pop_back();
        return slot;
    }

    void update_fixed_file(std::uint32_t slot, int fd) {
        const int result = io_uring_register_files_update(&ring_, slot + 1, &fd, 1);
        if (result < 0) {
            throw std::system_error(-result, std::generic_category(), "update io_uring file table");
        }
        if (result != 1) {
            throw std::runtime_error("io_uring did not update the requested registered file");
        }
    }

    void create_listener() {
        sockaddr_in address{};
        address.sin_family = AF_INET;
        address.sin_port = htons(config_.server.port);
        const int parse_result =
            inet_pton(AF_INET, config_.server.bind_address.c_str(), &address.sin_addr);
        if (parse_result != 1) {
            throw std::invalid_argument("bind address must be a valid IPv4 address");
        }

        listener_.reset(socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0));
        if (listener_.get() < 0) {
            throw std::system_error(errno, std::generic_category(), "create listening socket");
        }

        int reuse_address = 1;
        if (setsockopt(listener_.get(), SOL_SOCKET, SO_REUSEADDR, &reuse_address,
                       sizeof(reuse_address)) < 0) {
            throw std::system_error(errno, std::generic_category(), "set SO_REUSEADDR");
        }

        if (bind(listener_.get(), reinterpret_cast<const sockaddr*>(&address), sizeof(address)) <
            0) {
            throw std::system_error(errno, std::generic_category(), "bind listening socket");
        }

        if (listen(listener_.get(), 128) < 0) {
            throw std::system_error(errno, std::generic_category(), "listen on socket");
        }

        sockaddr_in bound_address{};
        socklen_t bound_address_length = sizeof(bound_address);
        if (getsockname(listener_.get(), reinterpret_cast<sockaddr*>(&bound_address),
                        &bound_address_length) < 0) {
            throw std::system_error(errno, std::generic_category(), "get listening socket address");
        }
        bound_port_ = ntohs(bound_address.sin_port);
    }

    io_uring_sqe* get_submission_entry() {
        auto* entry = io_uring_get_sqe(&ring_);
        if (entry == nullptr) {
            submit_pending();
            entry = io_uring_get_sqe(&ring_);
        }
        if (entry == nullptr) {
            throw std::runtime_error("io_uring submission queue is full");
        }
        return entry;
    }

    void submit_pending() {
        while (queued_entries_ > 0) {
            const int result = io_uring_submit(&ring_);
            if (result < 0) {
                throw std::system_error(-result, std::generic_category(), "submit io_uring queue");
            }
            if (result == 0) {
                if (config_.io_uring.sqpoll) {
                    queued_entries_ = 0;
                    return;
                }
                throw std::runtime_error("io_uring did not submit the queued operations");
            }
            queued_entries_ -= std::min(queued_entries_, static_cast<std::size_t>(result));
        }
    }

    void submit(io_uring_sqe* entry, Operation& operation) {
        io_uring_sqe_set_data(entry, &operation);
        ++queued_entries_;
        if (queued_entries_ >= config_.io_uring.batch_size) {
            submit_pending();
        }
    }

    void submit_accept() {
        accept_.address = {};
        accept_.address_length = sizeof(accept_.address);
        auto* entry = get_submission_entry();
        const int listener_fd = config_.io_uring.fixed_files ? 0 : listener_.get();
        io_uring_prep_accept(entry, listener_fd, reinterpret_cast<sockaddr*>(&accept_.address),
                             &accept_.address_length, SOCK_CLOEXEC | SOCK_NONBLOCK);
        if (config_.io_uring.fixed_files) {
            io_uring_sqe_set_flags(entry, IOSQE_FIXED_FILE);
        }
        submit(entry, accept_);
    }

    void submit_receive(Client& client) {
        const auto receive_offset = client.http_mode ? client.buffered_bytes : 0;
        const auto receive_size = client.buffer_size - receive_offset;
        auto* entry = get_submission_entry();
        const int fd = config_.io_uring.fixed_files ? client.fixed_file_index : client.fd.get();
        if (config_.io_uring.fixed_buffers) {
            io_uring_prep_read_fixed(entry, fd, client.buffer + receive_offset,
                                     static_cast<unsigned>(receive_size), 0, client.buffer_index);
        } else {
            io_uring_prep_recv(entry, fd, client.buffer + receive_offset, receive_size, 0);
        }
        if (config_.io_uring.fixed_files) {
            io_uring_sqe_set_flags(entry, IOSQE_FIXED_FILE);
        }
        submit(entry, client.receive);
    }

    void submit_send(Client& client) {
        const auto remaining = client.bytes_to_send - client.bytes_sent;
        auto* entry = get_submission_entry();
        const int fd = config_.io_uring.fixed_files ? client.fixed_file_index : client.fd.get();
        if (config_.io_uring.fixed_buffers) {
            io_uring_prep_write_fixed(entry, fd, client.buffer + client.bytes_sent,
                                      static_cast<unsigned>(remaining), 0, client.buffer_index);
        } else {
            io_uring_prep_send(entry, fd, client.buffer + client.bytes_sent, remaining,
                               MSG_NOSIGNAL);
        }
        if (config_.io_uring.fixed_files) {
            io_uring_sqe_set_flags(entry, IOSQE_FIXED_FILE);
        }
        submit(entry, client.send);
    }

    void handle_completion(Operation& operation, int result) {
        if (operation.kind == OperationKind::accept) {
            handle_accept(result);
            return;
        }

        if (operation.client == nullptr) {
            throw std::runtime_error("client operation has no associated connection");
        }

        if (operation.kind == OperationKind::receive) {
            handle_receive(*operation.client, result);
        } else {
            handle_send(*operation.client, result);
        }
    }

    void handle_accept(int result) {
        if (result >= 0) {
            FileDescriptor accepted_socket(result);
            if (clients_.size() < config_.server.max_connections) {
                int no_delay = 1;
                if (setsockopt(accepted_socket.get(), IPPROTO_TCP, TCP_NODELAY, &no_delay,
                               sizeof(no_delay)) < 0) {
                    throw std::system_error(errno, std::generic_category(), "set TCP_NODELAY");
                }

                const int client_fd = accepted_socket.get();
                const auto resource_slot = free_client_slots_.empty() ? 0 : acquire_client_slot();
                char* registered_buffer = nullptr;
                if (config_.io_uring.fixed_buffers) {
                    const auto buffer_offset =
                        static_cast<std::size_t>(resource_slot) * config_.server.buffer_size;
                    registered_buffer = fixed_buffer_storage_.data() + buffer_offset;
                }
                auto client = std::make_unique<Client>(
                    accepted_socket.release(), config_.server.buffer_size, resource_slot,
                    registered_buffer, config_.server.protocol == config::ServerProtocol::http);
                if (config_.io_uring.fixed_files) {
                    update_fixed_file(resource_slot, client_fd);
                }
                auto [position, inserted] = clients_.emplace(client_fd, std::move(client));
                if (!inserted) {
                    throw std::runtime_error("accepted socket descriptor is already tracked");
                }
                submit_receive(*position->second);
            }
            submit_accept();
            return;
        }

        if (result == -EINTR || result == -EAGAIN) {
            submit_accept();
            return;
        }
        throw std::system_error(-result, std::generic_category(), "accept client connection");
    }

    void handle_receive(Client& client, int result) {
        if (result < 0) {
            std::cerr << "io_uring receive failed: " << std::strerror(-result) << '\n';
        }
        if (result <= 0) {
            close_client(client.fd.get());
            return;
        }

        if (client.http_mode) {
            client.buffered_bytes += static_cast<std::size_t>(result);
            process_http_buffer(client);
            return;
        }

        client.bytes_to_send = static_cast<std::size_t>(result);
        client.bytes_sent = 0;
        submit_send(client);
    }

    void process_http_buffer(Client& client) {
        const auto request =
            parse_http_request(client.buffer, client.buffered_bytes, client.buffer_size);
        if (request.status == HttpParseStatus::incomplete) {
            submit_receive(client);
            return;
        }
        if (request.status == HttpParseStatus::invalid) {
            std::cerr << "invalid or oversized HTTP request; closing client connection\n";
            close_client(client.fd.get());
            return;
        }

        const auto extra_bytes = client.buffered_bytes - request.size;
        client.pending_bytes = request.close_connection ? 0 : extra_bytes;
        if (client.pending_bytes > 0) {
            std::memcpy(client.pending_buffer.data(), client.buffer + request.size,
                        client.pending_bytes);
        }
        client.close_after_send = request.close_connection;

        char* output = client.buffer;
        std::size_t response_size = 0;
        const auto append = [&](std::string_view value) {
            if (value.size() > client.buffer_size - response_size) {
                throw std::runtime_error("HTTP response does not fit in the client buffer");
            }
            std::memcpy(output + response_size, value.data(), value.size());
            response_size += value.size();
        };
        append("HTTP/1.1 200 OK\r\nContent-Length: ");
        char content_length[std::numeric_limits<std::uint32_t>::digits10 + 2]{};
        const auto [end, error] =
            std::to_chars(content_length, content_length + sizeof(content_length),
                          config_.server.response_body_size);
        if (error != std::errc{}) {
            throw std::runtime_error("could not format HTTP response content length");
        }
        append(std::string_view(content_length, static_cast<std::size_t>(end - content_length)));
        append("\r\nContent-Type: text/plain\r\nConnection: ");
        append(request.close_connection ? "close\r\n\r\n" : "keep-alive\r\n\r\n");
        const auto response_body_size = static_cast<std::size_t>(config_.server.response_body_size);
        if (response_body_size > client.buffer_size - response_size) {
            throw std::runtime_error("HTTP response body does not fit in the client buffer");
        }
        std::memset(output + response_size, 'x', response_body_size);
        response_size += response_body_size;

        client.buffered_bytes = 0;
        client.bytes_to_send = response_size;
        client.bytes_sent = 0;
        submit_send(client);
    }

    void handle_send(Client& client, int result) {
        if (result < 0) {
            std::cerr << "io_uring send failed: " << std::strerror(-result) << '\n';
        }
        if (result <= 0) {
            close_client(client.fd.get());
            return;
        }

        client.bytes_sent += static_cast<std::size_t>(result);
        if (client.bytes_sent < client.bytes_to_send) {
            submit_send(client);
            return;
        }

        if (client.http_mode) {
            if (client.close_after_send) {
                close_client(client.fd.get());
                return;
            }
            if (client.pending_bytes > 0) {
                std::memcpy(client.buffer, client.pending_buffer.data(), client.pending_bytes);
                client.buffered_bytes = client.pending_bytes;
                client.pending_bytes = 0;
                process_http_buffer(client);
                return;
            }
            client.buffered_bytes = 0;
        }
        submit_receive(client);
    }

    void close_client(int fd) {
        const auto client = clients_.find(fd);
        if (client == clients_.end()) {
            return;
        }
        const auto resource_slot = client->second->resource_slot;
        if (config_.io_uring.fixed_files) {
            // Ensure the peer sees closure before the ring drops its registered reference.
            if (shutdown(client->second->fd.get(), SHUT_RDWR) < 0 && errno != ENOTCONN &&
                errno != EINVAL) {
                std::cerr << "shutdown client connection failed: " << std::strerror(errno) << '\n';
            }
            update_fixed_file(resource_slot, -1);
        }
        clients_.erase(fd);
        if (config_.io_uring.fixed_buffers || config_.io_uring.fixed_files) {
            free_client_slots_.push_back(resource_slot);
        }
    }

    const config::ExperimentConfig& config_;
    io_uring ring_{};
    bool ring_initialized_{false};
    FileDescriptor listener_;
    Operation accept_{OperationKind::accept};
    std::unordered_map<int, std::unique_ptr<Client>> clients_;
    std::vector<char> fixed_buffer_storage_;
    std::vector<std::uint32_t> free_client_slots_;
    std::size_t queued_entries_{0};
    std::uint16_t bound_port_{0};
};

} // namespace

void run_tcp_echo_server(const config::ExperimentConfig& config) {
    TcpEchoServer server(config);
    server.run();
}

} // namespace latency_lab::io
