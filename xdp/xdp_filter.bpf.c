#include <linux/bpf.h>
#include <linux/if_ether.h>
#include <linux/in.h>
#include <linux/ip.h>
#include <linux/tcp.h>
#include <linux/types.h>

#include <bpf/bpf_endian.h>
#include <bpf/bpf_helpers.h>

enum packet_counter {
    PACKETS_PASSED,
    PACKETS_DROPPED,
    PACKETS_ABORTED,
    PACKET_COUNTER_COUNT,
};

enum {
    IPV4_FRAGMENT_MASK = 0x3fff,
};

struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 256);
    __type(key, __u16);
    __type(value, __u32);
} port_rules SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 256);
    __type(key, __u32);
    __type(value, __u32);
} ip_rules SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
    __uint(max_entries, PACKET_COUNTER_COUNT);
    __type(key, __u32);
    __type(value, __u64);
} packet_counters SEC(".maps");

static __always_inline void count_packet(__u32 counter) {
    __u64 *count = bpf_map_lookup_elem(&packet_counters, &counter);
    if (count != NULL) {
        *count += 1;
    }
}

static __always_inline int finish_packet(int action) {
    switch (action) {
    case XDP_PASS:
        count_packet(PACKETS_PASSED);
        break;
    case XDP_DROP:
        count_packet(PACKETS_DROPPED);
        break;
    default:
        count_packet(PACKETS_ABORTED);
        break;
    }

    return action;
}

SEC("xdp")
int xdp_port_filter(struct xdp_md *ctx) {
    void *data = (void *)(long)ctx->data;
    void *data_end = (void *)(long)ctx->data_end;
    struct ethhdr *ethernet = data;

    if ((void *)(ethernet + 1) > data_end) {
        return finish_packet(XDP_ABORTED);
    }
    if (bpf_ntohs(ethernet->h_proto) != ETH_P_IP) {
        return finish_packet(XDP_PASS);
    }

    struct iphdr *ipv4 = (void *)(ethernet + 1);
    if ((void *)(ipv4 + 1) > data_end || ipv4->version != 4 || ipv4->ihl < 5) {
        return finish_packet(XDP_ABORTED);
    }

    __u32 ip_header_length = (__u32)ipv4->ihl * 4;
    void *ip_header_end = (void *)ipv4 + ip_header_length;
    if (ip_header_end > data_end) {
        return finish_packet(XDP_ABORTED);
    }

    __u32 ip_total_length = bpf_ntohs(ipv4->tot_len);
    if (ip_total_length < ip_header_length) {
        return finish_packet(XDP_ABORTED);
    }
    __u32 available_ip_length = (__u32)(data_end - (void *)ipv4);
    if (ip_total_length > available_ip_length) {
        return finish_packet(XDP_ABORTED);
    }

    __u32 *ip_rule = bpf_map_lookup_elem(&ip_rules, &ipv4->daddr);
    if (ip_rule != NULL) {
        if (*ip_rule != XDP_PASS && *ip_rule != XDP_DROP) {
            return finish_packet(XDP_ABORTED);
        }
        return finish_packet((int)*ip_rule);
    }

    if (ipv4->protocol != IPPROTO_TCP) {
        return finish_packet(XDP_PASS);
    }

    if ((bpf_ntohs(ipv4->frag_off) & IPV4_FRAGMENT_MASK) != 0) {
        return finish_packet(XDP_PASS);
    }

    struct tcphdr *tcp = ip_header_end;
    if ((void *)(tcp + 1) > data_end || tcp->doff < 5) {
        return finish_packet(XDP_ABORTED);
    }
    __u32 tcp_header_length = (__u32)tcp->doff * 4;
    if (tcp_header_length > ip_total_length - ip_header_length ||
        (void *)tcp + tcp_header_length > data_end) {
        return finish_packet(XDP_ABORTED);
    }

    __u16 destination_port = bpf_ntohs(tcp->dest);
    __u32 *rule = bpf_map_lookup_elem(&port_rules, &destination_port);
    if (rule == NULL) {
        return finish_packet(XDP_PASS);
    }
    if (*rule != XDP_PASS && *rule != XDP_DROP) {
        return finish_packet(XDP_ABORTED);
    }

    return finish_packet((int)*rule);
}

char LICENSE[] SEC("license") = "GPL";
