#include "latency_lab/io/tcp_echo_server.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <signal.h>
#include <sys/socket.h>
#include <unistd.h>

#include <liburing.h>

#include <cerrno>
#include <csignal>
#include <cstddef>
#include <cstdint>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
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
    SignalHandlers() {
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

        stop_requested = 0;
        active_ = true;
    }

    ~SignalHandlers() {
        if (active_) {
            sigaction(SIGINT, &old_interrupt_, nullptr);
            sigaction(SIGTERM, &old_terminate_, nullptr);
        }
    }

    SignalHandlers(const SignalHandlers&) = delete;
    SignalHandlers& operator=(const SignalHandlers&) = delete;

  private:
    struct sigaction old_interrupt_ {};
    struct sigaction old_terminate_ {};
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

struct Client;

struct Operation {
    OperationKind kind;
    Client* client{nullptr};
    sockaddr_storage address{};
    socklen_t address_length{sizeof(address)};
};

struct Client {
    explicit Client(int socket, std::size_t buffer_size)
        : fd(socket), buffer(buffer_size), receive{OperationKind::receive, this},
          send{OperationKind::send, this} {}

    FileDescriptor fd;
    std::vector<char> buffer;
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
        const int result = io_uring_queue_init(config_.io_uring.queue_depth, &ring_, 0);
        if (result < 0) {
            throw std::system_error(-result, std::generic_category(), "initialize io_uring");
        }
        ring_initialized_ = true;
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
        SignalHandlers signal_handlers;
        submit_accept();

        std::cout << "Listening on " << config_.server.bind_address << ':' << bound_port_
                  << " (io_uring queue depth " << config_.io_uring.queue_depth << ")\n"
                  << "Press Ctrl-C to stop.\n"
                  << std::flush;

        while (stop_requested == 0) {
            io_uring_cqe* completion = nullptr;
            const int result = io_uring_wait_cqe(&ring_, &completion);
            if (result == -EINTR && stop_requested != 0) {
                break;
            }
            if (result < 0) {
                throw std::system_error(-result, std::generic_category(), "wait for io_uring CQE");
            }

            auto* operation = static_cast<Operation*>(io_uring_cqe_get_data(completion));
            const int completion_result = completion->res;
            io_uring_cqe_seen(&ring_, completion);

            if (operation == nullptr) {
                throw std::runtime_error("io_uring completion has no associated operation");
            }
            handle_completion(*operation, completion_result);
        }
    }

  private:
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
            const int result = io_uring_submit(&ring_);
            if (result < 0) {
                throw std::system_error(-result, std::generic_category(), "submit io_uring queue");
            }
            entry = io_uring_get_sqe(&ring_);
        }
        if (entry == nullptr) {
            throw std::runtime_error("io_uring submission queue is full");
        }
        return entry;
    }

    void submit(io_uring_sqe* entry, Operation& operation) {
        io_uring_sqe_set_data(entry, &operation);
        const int result = io_uring_submit(&ring_);
        if (result < 0) {
            throw std::system_error(-result, std::generic_category(), "submit io_uring operation");
        }
        if (result == 0) {
            throw std::runtime_error("io_uring did not submit the requested operation");
        }
    }

    void submit_accept() {
        accept_.address = {};
        accept_.address_length = sizeof(accept_.address);
        auto* entry = get_submission_entry();
        io_uring_prep_accept(&*entry, listener_.get(),
                             reinterpret_cast<sockaddr*>(&accept_.address), &accept_.address_length,
                             SOCK_CLOEXEC | SOCK_NONBLOCK);
        submit(entry, accept_);
    }

    void submit_receive(Client& client) {
        auto* entry = get_submission_entry();
        io_uring_prep_recv(entry, client.fd.get(), client.buffer.data(), client.buffer.size(), 0);
        submit(entry, client.receive);
    }

    void submit_send(Client& client) {
        const auto remaining = client.bytes_to_send - client.bytes_sent;
        auto* entry = get_submission_entry();
        io_uring_prep_send(entry, client.fd.get(), client.buffer.data() + client.bytes_sent,
                           remaining, MSG_NOSIGNAL);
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
                auto client =
                    std::make_unique<Client>(accepted_socket.release(), config_.server.buffer_size);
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
        if (result <= 0) {
            close_client(client.fd.get());
            return;
        }

        client.bytes_to_send = static_cast<std::size_t>(result);
        client.bytes_sent = 0;
        submit_send(client);
    }

    void handle_send(Client& client, int result) {
        if (result <= 0) {
            close_client(client.fd.get());
            return;
        }

        client.bytes_sent += static_cast<std::size_t>(result);
        if (client.bytes_sent < client.bytes_to_send) {
            submit_send(client);
            return;
        }
        submit_receive(client);
    }

    void close_client(int fd) {
        clients_.erase(fd);
    }

    const config::ExperimentConfig& config_;
    io_uring ring_{};
    bool ring_initialized_{false};
    FileDescriptor listener_;
    Operation accept_{OperationKind::accept};
    std::unordered_map<int, std::unique_ptr<Client>> clients_;
    std::uint16_t bound_port_{0};
};

} // namespace

void run_tcp_echo_server(const config::ExperimentConfig& config) {
    TcpEchoServer server(config);
    server.run();
}

} // namespace latency_lab::io
