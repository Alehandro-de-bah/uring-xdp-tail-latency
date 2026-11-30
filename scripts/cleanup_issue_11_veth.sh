#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
    printf 'Run this script with sudo.\n' >&2
    exit 1
fi

for namespace in i11-client i11-server; do
    if ip netns list | awk '{print $1}' | grep -Fxq "$namespace"; then
        ip netns del "$namespace"
    fi
done
