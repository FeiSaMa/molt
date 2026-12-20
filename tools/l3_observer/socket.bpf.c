// SPDX-License-Identifier: GPL-2.0
/*
 * M3a socket stream observer prototype for molt C-1.
 *
 * Hooks (one ringbuf stream, per-CPU seq and loss accounting):
 *   kprobe/kretprobe security_socket_connect - connect attempt + result
 *   kprobe/kretprobe sock_sendmsg             - submit (single send) + result
 *
 * One event per call is emitted at kretprobe; entry arguments are stashed in
 * a per-pid hash map.  Synthetic loopback verification only.
 */
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include <bpf/bpf_core_read.h>

#include "l3_socket_event.h"

#define L3_AF_INET 2
#define L3_AF_INET6 10

struct {
    __uint(type, BPF_MAP_TYPE_RINGBUF);
    __uint(max_entries, 64 * 1024);
} events SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, struct l3_socket_cpu_stats);
} stats SEC(".maps");

/* Global (not per-CPU) counter so seq is unique across CPUs/tasks. */
struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, __u64);
} seq_counter SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, struct l3_socket_config);
} l3_config SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 1024);
    __type(key, __u64);
    __type(value, struct l3_socket_call_args);
} call_args SEC(".maps");

struct emit_ctx {
    struct l3_socket_cpu_stats *stats;
    __u64 seq;
    __u32 cpu;
};

static __always_inline int armed(void)
{
    __u32 zero = 0;
    struct l3_socket_config *cfg = bpf_map_lookup_elem(&l3_config, &zero);

    return cfg && cfg->armed;
}

static __always_inline int is_producer(void)
{
    char comm[16];

    if (bpf_get_current_comm(comm, sizeof(comm)) != 0)
        return 0;
    return __builtin_memcmp(comm, "producer", 8) == 0;
}

static __always_inline struct l3_socket_raw_event *
ev_begin(struct emit_ctx *c, __u32 kind)
{
    __u32 zero = 0;

    c->stats = bpf_map_lookup_elem(&stats, &zero);
    if (!c->stats)
        return 0;
    __sync_fetch_and_add(&c->stats->eligible, 1);

    __u64 *seqp = bpf_map_lookup_elem(&seq_counter, &zero);
    if (!seqp) {
        __sync_fetch_and_add(&c->stats->reserve_fail, 1);
        return 0;
    }
    c->seq = __sync_fetch_and_add(seqp, 1) + 1;

    struct l3_socket_raw_event *ev =
        bpf_ringbuf_reserve(&events, sizeof(*ev), 0);
    if (!ev) {
        __sync_fetch_and_add(&c->stats->reserve_fail, 1);
        return 0;
    }
    c->cpu = bpf_get_smp_processor_id();
    __builtin_memset(ev, 0, sizeof(*ev));
    ev->seq = c->seq;
    ev->ktime_ns = bpf_ktime_get_ns();
    ev->kind = kind;
    ev->cpu = c->cpu;
    return ev;
}

static __always_inline void ev_submit(struct emit_ctx *c,
                                      struct l3_socket_raw_event *ev)
{
    bpf_ringbuf_submit(ev, 0);
    __sync_fetch_and_add(&c->stats->submitted, 1);
}

static __always_inline void fill_common(struct l3_socket_raw_event *ev,
                                        const struct l3_socket_call_args *a,
                                        __u32 err)
{
    ev->sock = a->sock;
    ev->file = a->file;
    ev->sk = a->sk;
    ev->sk_cookie = a->sk_cookie;
    ev->len = a->len;
    ev->family = a->family;
    ev->type = a->type;
    ev->peer_family = a->peer_family;
    ev->peer_port = a->peer_port;
    ev->local_port = a->local_port;
    ev->remote_port = a->remote_port;
    ev->sockaddr_len = a->sockaddr_len;
    __builtin_memcpy(ev->comm, a->comm, sizeof(ev->comm));
    __builtin_memcpy(ev->peer_addr, a->peer_addr, sizeof(ev->peer_addr));
    ev->err_bits = err | a->err_bits;
}

static __always_inline void read_task(__u64 *pid, __u64 *tgid, __u8 *comm,
                                      __u32 *err)
{
    __u64 pt = bpf_get_current_pid_tgid();

    *pid = (__u32)pt;
    *tgid = (__u32)(pt >> 32);
    if (bpf_get_current_comm(comm, L3_SOCKET_COMM_SIZE) != 0)
        *err |= L3_SK_ERR_COMM;
}

static __always_inline void read_sock_common(struct l3_socket_call_args *a,
                                             struct socket *sock)
{
    struct sock *sk = 0;
    __u16 dport = 0;

    if (sock) {
        a->file = (__u64)BPF_CORE_READ(sock, file);
        if (!a->file)
            a->err_bits |= L3_SK_ERR_FILE;
        a->type = BPF_CORE_READ(sock, type);
        sk = BPF_CORE_READ(sock, sk);
        if (!sk) {
            a->err_bits |= L3_SK_ERR_SK;
        } else {
            a->sk = (__u64)sk;
            a->family = BPF_CORE_READ(sk, __sk_common.skc_family);
            dport = BPF_CORE_READ(sk, __sk_common.skc_dport);
            a->remote_port = __builtin_bswap16(dport);
            a->local_port = BPF_CORE_READ(sk, __sk_common.skc_num);
            a->sk_cookie = BPF_CORE_READ(sk, __sk_common.skc_cookie.counter);
        }
    } else {
        a->err_bits |= L3_SK_ERR_SOCK;
    }
}

SEC("kprobe/inet_stream_connect")
int on_connect_enter(struct pt_regs *ctx)
{
    if (!armed() || !is_producer())
        return 0;
    __u64 key = bpf_get_current_pid_tgid();
    struct l3_socket_call_args a;

    __builtin_memset(&a, 0, sizeof(a));
    if (bpf_get_current_comm(a.comm, sizeof(a.comm)) != 0)
        a.err_bits |= L3_SK_ERR_COMM;

    struct socket *sock = (struct socket *)PT_REGS_PARM1(ctx);
    struct sockaddr *addr = (struct sockaddr *)PT_REGS_PARM2(ctx);
    int addrlen = (int)PT_REGS_PARM3(ctx);

    a.sock = (__u64)sock;
    a.sockaddr_len = addrlen < 0 ? 0 : (__u32)addrlen;
    read_sock_common(&a, sock);

    if (addr && addrlen >= 2) {
        __u16 fam = 0;
        if (bpf_probe_read_kernel(&fam, sizeof(fam), addr) != 0) {
            a.err_bits |= L3_SK_ERR_SOCKADDR;
        } else {
            a.peer_family = fam;
            if (fam == L3_AF_INET && addrlen >= 8) {
                __u16 port = 0;
                __u32 ip = 0;
                if (bpf_probe_read_kernel(&port, sizeof(port),
                                          (void *)addr + 2) != 0 ||
                    bpf_probe_read_kernel(&ip, sizeof(ip),
                                          (void *)addr + 4) != 0) {
                    a.err_bits |= L3_SK_ERR_SOCKADDR;
                } else {
                    a.peer_port = __builtin_bswap16(port);
                    __builtin_memcpy(a.peer_addr, &ip, sizeof(ip));
                }
            } else if (fam == L3_AF_INET6 && addrlen >= 24) {
                __u16 port = 0;
                __u8 ip6[16] = {0};
                if (bpf_probe_read_kernel(&port, sizeof(port),
                                          (void *)addr + 2) != 0 ||
                    bpf_probe_read_kernel(ip6, sizeof(ip6),
                                          (void *)addr + 8) != 0) {
                    a.err_bits |= L3_SK_ERR_SOCKADDR;
                } else {
                    a.peer_port = __builtin_bswap16(port);
                    __builtin_memcpy(a.peer_addr, ip6, sizeof(ip6));
                }
            }
        }
    } else {
        a.err_bits |= L3_SK_ERR_SOCKADDR;
    }
    bpf_map_update_elem(&call_args, &key, &a, BPF_ANY);
    return 0;
}

static __always_inline int emit_from_args(__u32 kind, long ret)
{
    __u64 key = bpf_get_current_pid_tgid();
    struct l3_socket_call_args *a = bpf_map_lookup_elem(&call_args, &key);
    struct emit_ctx c;
    struct l3_socket_raw_event *ev;

    if (!a)
        return 0;
    ev = ev_begin(&c, kind);
    if (!ev) {
        bpf_map_delete_elem(&call_args, &key);
        return 0;
    }
    fill_common(ev, a, 0);
    bpf_map_delete_elem(&call_args, &key);
    __u64 pid, tgid;
    __u32 err = 0;
    read_task(&pid, &tgid, ev->comm, &err);
    ev->pid = (__u32)pid;
    ev->tgid = (__u32)tgid;
    ev->err_bits |= err;
    ev->ret = ret;
    ev_submit(&c, ev);
    return 0;
}

SEC("kretprobe/inet_stream_connect")
int on_connect_return(struct pt_regs *ctx)
{
    if (!armed() || !is_producer())
        return 0;
    __u64 key = bpf_get_current_pid_tgid();
    struct l3_socket_call_args *a = bpf_map_lookup_elem(&call_args, &key);

    if (a && a->sock)
        read_sock_common(a, (struct socket *)a->sock);
    return emit_from_args(L3_SK_CONNECT, (long)(int)PT_REGS_RC(ctx));
}

SEC("kprobe/tcp_sendmsg")
int on_send_enter(struct pt_regs *ctx)
{
    if (!armed() || !is_producer())
        return 0;
    __u64 key = bpf_get_current_pid_tgid();
    struct l3_socket_call_args a;
    struct sock *sk = (struct sock *)PT_REGS_PARM1(ctx);
    struct socket *sock = 0;

    __builtin_memset(&a, 0, sizeof(a));
    if (bpf_get_current_comm(a.comm, sizeof(a.comm)) != 0)
        a.err_bits |= L3_SK_ERR_COMM;
    if (sk)
        sock = BPF_CORE_READ(sk, sk_socket);
    a.sock = (__u64)sock;
    a.len = (__u32)PT_REGS_PARM3(ctx);
    read_sock_common(&a, sock);
    bpf_map_update_elem(&call_args, &key, &a, BPF_ANY);
    return 0;
}

SEC("kretprobe/tcp_sendmsg")
int on_send_return(struct pt_regs *ctx)
{
    if (!armed() || !is_producer())
        return 0;
    return emit_from_args(L3_SK_SUBMIT, (long)(int)PT_REGS_RC(ctx));
}

char LICENSE[] SEC("license") = "GPL";
