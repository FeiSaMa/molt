/* SPDX-License-Identifier: GPL-2.0 */
/* M3a socket stream event layout (schema 3). */
#ifndef L3_SOCKET_EVENT_H
#define L3_SOCKET_EVENT_H

#define L3_SOCKET_SCHEMA 3
#define L3_SOCKET_COMM_SIZE 16

enum l3_socket_kind {
    L3_SK_CONNECT = 1,
    L3_SK_SUBMIT = 2,
};

enum l3_socket_err {
    L3_SK_ERR_TASK = 1u << 0,
    L3_SK_ERR_COMM = 1u << 1,
    L3_SK_ERR_SOCK = 1u << 2,
    L3_SK_ERR_FILE = 1u << 3,
    L3_SK_ERR_SK = 1u << 4,
    L3_SK_ERR_SOCKADDR = 1u << 5,
    L3_SK_ERR_LEN = 1u << 6,
    L3_SK_ERR_MAP = 1u << 7,
};

struct l3_socket_raw_event {
    __u64 seq;
    __u64 ktime_ns;
    __u64 sock;
    __u64 file;
    __u64 sk;
    __u64 sk_cookie;
    __u64 len;
    __s64 ret;
    __u32 kind;
    __u32 cpu;
    __u32 pid;
    __u32 tgid;
    __u32 family;
    __u32 type;
    __u32 peer_family;
    __u32 peer_port;
    __u32 local_port;
    __u32 remote_port;
    __u32 sockaddr_len;
    __u32 err_bits;
    __u8 comm[L3_SOCKET_COMM_SIZE];
    __u8 peer_addr[16];
};

struct l3_socket_call_args {
    __u64 sock;
    __u64 file;
    __u64 sk;
    __u64 sk_cookie;
    __u64 len;
    __u32 family;
    __u32 type;
    __u32 peer_family;
    __u32 peer_port;
    __u32 local_port;
    __u32 remote_port;
    __u32 sockaddr_len;
    __u32 err_bits;
    __u8 comm[L3_SOCKET_COMM_SIZE];
    __u8 peer_addr[16];
};

struct l3_socket_cpu_stats {
    __u64 eligible;
    __u64 submitted;
    __u64 reserve_fail;
    __u64 read_err;
    __u64 map_err;
    __u64 discard;
};

struct l3_socket_config {
    __u32 armed;
    __u32 pad;
};

_Static_assert(sizeof(struct l3_socket_raw_event) == 144,
               "socket raw event layout changed");
_Static_assert(sizeof(struct l3_socket_cpu_stats) == 48,
               "socket cpu stats layout changed");
_Static_assert(sizeof(struct l3_socket_config) == 8,
               "socket config layout changed");

#endif
