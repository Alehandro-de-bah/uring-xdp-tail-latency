#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
    printf 'Run this script with sudo.\n' >&2
    exit 1
fi

client_ns=i11-client
server_ns=i11-server
client_if=veth-i11c
server_if=veth-i11s

for namespace in "$client_ns" "$server_ns"; do
    if ip netns list | awk '{print $1}' | grep -Fxq "$namespace"; then
        printf 'Network namespace already exists: %s\n' "$namespace" >&2
        exit 1
    fi
done

for interface in "$client_if" "$server_if"; do
    if ip link show "$interface" >/dev/null 2>&1; then
        printf 'Network interface already exists: %s\n' "$interface" >&2
        exit 1
    fi
done

cleanup_partial_setup() {
    ip netns del "$client_ns" >/dev/null 2>&1 || true
    ip netns del "$server_ns" >/dev/null 2>&1 || true
    ip link del "$client_if" >/dev/null 2>&1 || true
}
trap cleanup_partial_setup ERR

ip netns add "$client_ns"
ip netns add "$server_ns"
ip link add "$client_if" type veth peer name "$server_if"
ip link set "$client_if" netns "$client_ns"
ip link set "$server_if" netns "$server_ns"

ip -n "$client_ns" link set lo up
ip -n "$client_ns" address add 198.18.11.1/24 dev "$client_if"
ip -n "$client_ns" link set "$client_if" up
ip -n "$server_ns" link set lo up
ip -n "$server_ns" address add 198.18.11.2/24 dev "$server_if"
ip -n "$server_ns" address add 198.18.11.3/24 dev "$server_if"
ip -n "$server_ns" link set "$server_if" up

trap - ERR
ip -n "$client_ns" -brief address show
ip -n "$server_ns" -brief address show
