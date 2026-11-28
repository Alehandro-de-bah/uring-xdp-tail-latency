#!/usr/bin/env python3
"""Send rate-limited UDP background traffic for a fixed duration."""

import argparse
import socket
import time


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--rate-bps", required=True, type=int)
    parser.add_argument("--duration", required=True, type=float)
    parser.add_argument("--packet-bytes", type=int, default=1200)
    args = parser.parse_args()
    if not (1 <= args.port <= 65535) or args.rate_bps <= 0 or args.duration <= 0:
        parser.error("port, rate and duration must be positive and port must be <= 65535")
    if not (1 <= args.packet_bytes <= 65507):
        parser.error("packet size must be between 1 and 65507 bytes")

    payload = b"x" * args.packet_bytes
    packet_interval = args.packet_bytes * 8 / args.rate_bps
    deadline = time.monotonic() + args.duration
    next_send = time.monotonic()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        while next_send < deadline:
            sock.sendto(payload, (args.host, args.port))
            next_send += packet_interval
            delay = next_send - time.monotonic()
            if delay > 0:
                time.sleep(min(delay, max(0, deadline - time.monotonic())))


if __name__ == "__main__":
    main()
