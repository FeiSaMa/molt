#ifndef MOLT_L3_M2_EVENT_H
#define MOLT_L3_M2_EVENT_H

/*
 * M2 prototype event schema.  This is independent of the M1 synthetic
 * replay schema in event.h.  The raw layout is shared only by the BPF
 * producer and the userspace collector; JSON output is documented in
 * README.md.
 */

#define L3_M2_SCHEMA 2
#define L3_M2_COMM_SIZE 16
#define L3_M2_FILENAME_SIZE 128

enum l3_m2_kind {
    L3_M2_SYS_ENTER = 1,
    L3_M2_SYS_EXIT = 2,
    L3_M2_KCLONE_ENTER = 3,
    L3_M2_KCLONE_RETURN = 4,
    L3_M2_FORK = 5,
    L3_M2_EXEC = 6,
    L3_M2_EXIT = 7,
};

enum l3_m2_err {
    L3_M2_ERR_TASK_ID = 1u << 0,
    L3_M2_ERR_PPID = 1u << 1,
    L3_M2_ERR_COMM = 1u << 2,
    L3_M2_ERR_NS_LEVEL = 1u << 3,
    L3_M2_ERR_FLAGS = 1u << 4,
    L3_M2_ERR_EXIT_SIGNAL = 1u << 5,
    L3_M2_ERR_CHILD = 1u << 6,
    L3_M2_ERR_FILENAME = 1u << 7,
    L3_M2_ERR_TRACE_ARG = 1u << 8,
    L3_M2_ERR_MAP = 1u << 9,
};

#define L3_M2_ERR_READ_MASK (~(L3_M2_ERR_MAP))

struct l3_m2_raw_event {
    __u64 seq;
    __u64 ktime_ns;
    __u64 flags;
    __s64 ret;
    __u64 arg0;
    __u64 arg1;
    __u32 kind;
    __u32 cpu;
    __u32 pid;
    __u32 tgid;
    __u32 ppid;
    __u32 ns_level;
    __u32 child_pid;
    __u32 child_tgid;
    __u32 child_ns_level;
    __u32 syscall_nr;
    __u32 old_pid;
    __s32 exit_signal;
    __u32 err_bits;
    __u8 comm[L3_M2_COMM_SIZE];
    __u8 child_comm[L3_M2_COMM_SIZE];
    __u8 filename[L3_M2_FILENAME_SIZE];
    __u8 group_dead;
    __u8 pad[3];
};

struct l3_m2_cpu_stats {
    __u64 eligible;
    __u64 submitted;
    __u64 reserve_fail;
    __u64 read_err;
    __u64 map_err;
    __u64 discard;
};

struct l3_m2_config {
    __u32 armed;
    __u32 filter_tree;
};

_Static_assert(sizeof(struct l3_m2_raw_event) == 264, "raw event layout changed");
_Static_assert(sizeof(struct l3_m2_cpu_stats) == 48, "cpu stats layout changed");
_Static_assert(sizeof(struct l3_m2_config) == 8, "config layout changed");

#endif
