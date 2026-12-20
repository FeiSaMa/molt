// SPDX-License-Identifier: GPL-2.0
/*
 * M2 synthetic lifecycle observer prototype for molt C-1.
 *
 * Hooks (one ringbuf stream, per-CPU seq and loss accounting):
 *   kprobe/copy_process       - non-racy kernel copy of clone args (flags);
 *                               common path for fork/vfork/clone/clone3
 *   kretprobe/copy_process    - task_struct* -> child pid, or ERR_PTR errno
 *   raw_syscalls/sys_enter   - filtered create syscalls (clone/fork/vfork/clone3)
 *   raw_syscalls/sys_exit    - filtered create syscalls, including early rejects
 *   sched_process_fork       - birth (parent/child pid/tgid/comm)
 *   sched_process_exec       - exec (old_pid, filename)
 *   sched_process_exit       - exit
 *
 * Only synthetic producer verification.  This is not req4-7 coverage and
 * does not attempt native qualification.
 */

#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include <bpf/bpf_core_read.h>

#include "l3_m2_event.h"

#ifndef __always_inline
#define __always_inline inline __attribute__((always_inline))
#endif

#define L3_M2_SYS_CLONE 56
#define L3_M2_SYS_FORK 57
#define L3_M2_SYS_VFORK 58
#define L3_M2_SYS_CLONE3 435

struct {
    __uint(type, BPF_MAP_TYPE_RINGBUF);
    __uint(max_entries, 64 * 1024);
} events SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, struct l3_m2_cpu_stats);
} stats SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, __u64);
} seq_counter SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, struct l3_m2_config);
} l3_config SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 4096);
    __type(key, __u32);
    __type(value, __u32);
} tracked SEC(".maps");

struct emit_ctx {
    struct l3_m2_cpu_stats *stats;
    __u64 seq;
    __u32 cpu;
};

static __always_inline __u32 capture_mode(void)
{
    __u32 zero = 0;
    struct l3_m2_config *cfg = bpf_map_lookup_elem(&l3_config, &zero);

    if (!cfg || !cfg->armed)
        return 0;
    return cfg->filter_tree ? 2 : 1;
}

static __always_inline int is_tracked(__u32 pid)
{
    return bpf_map_lookup_elem(&tracked, &pid) != 0;
}

static __always_inline struct l3_m2_raw_event *
ev_begin(struct emit_ctx *c, __u32 kind)
{
    __u32 zero = 0;

    c->stats = bpf_map_lookup_elem(&stats, &zero);
    if (!c->stats)
        return 0;
    __sync_fetch_and_add(&c->stats->eligible, 1);

    __u64 *seqp = bpf_map_lookup_elem(&seq_counter, &zero);
    if (!seqp) {
        __sync_fetch_and_add(&c->stats->discard, 1);
        return 0;
    }
    c->seq = __sync_fetch_and_add(seqp, 1) + 1;
    c->cpu = bpf_get_smp_processor_id();

    struct l3_m2_raw_event *ev = bpf_ringbuf_reserve(&events, sizeof(*ev), 0);
    if (!ev) {
        __sync_fetch_and_add(&c->stats->reserve_fail, 1);
        return 0;
    }
    __builtin_memset(ev, 0, sizeof(*ev));
    ev->kind = kind;
    ev->cpu = c->cpu;
    ev->seq = c->seq;
    ev->ktime_ns = bpf_ktime_get_ns();
    return ev;
}

static __always_inline void ev_submit(struct emit_ctx *c, struct l3_m2_raw_event *ev)
{
    __u32 bits = ev->err_bits;

    if (bits & L3_M2_ERR_READ_MASK)
        __sync_fetch_and_add(&c->stats->read_err, 1);
    if (bits & L3_M2_ERR_MAP)
        __sync_fetch_and_add(&c->stats->map_err, 1);
    __sync_fetch_and_add(&c->stats->submitted, 1);
    bpf_ringbuf_submit(ev, 0);
}

static __always_inline int read_string(char *dst, __u32 size,
                                       const char *src)
{
    long got = bpf_probe_read_kernel_str(dst, size, src);

    if (got <= 0) {
        dst[0] = 0;
        return -1;
    }
    dst[size - 1] = 0;
    return 0;
}

static __always_inline __u32 read_task_tail(struct l3_m2_raw_event *ev,
                                            struct task_struct *task)
{
    __u32 err = 0;
    struct task_struct *parent = 0;
    __u32 ppid = 0;
    struct pid *tpid = 0;
    __u32 level = 0;

    if (!task)
        return L3_M2_ERR_TRACE_ARG | L3_M2_ERR_PPID | L3_M2_ERR_COMM |
               L3_M2_ERR_NS_LEVEL;

    if (bpf_core_read(&parent, sizeof(parent), &task->real_parent) || !parent ||
        bpf_core_read(&ppid, sizeof(ppid), &parent->tgid))
        err |= L3_M2_ERR_PPID;
    ev->ppid = ppid;

    if (bpf_core_read(ev->comm, sizeof(ev->comm), &task->comm)) {
        err |= L3_M2_ERR_COMM;
        ev->comm[0] = 0;
    }
    ev->comm[L3_M2_COMM_SIZE - 1] = 0;

    if (bpf_core_read(&tpid, sizeof(tpid), &task->thread_pid) || !tpid ||
        bpf_core_read(&level, sizeof(level), &tpid->level))
        err |= L3_M2_ERR_NS_LEVEL;
    ev->ns_level = level;
    return err;
}

static __always_inline __u32 read_task_common(struct l3_m2_raw_event *ev,
                                              struct task_struct *task)
{
    __u32 err = 0;
    __u32 pid = 0;
    __u32 tgid = 0;

    if (!task)
        return L3_M2_ERR_TASK_ID | L3_M2_ERR_TRACE_ARG |
               L3_M2_ERR_PPID | L3_M2_ERR_COMM | L3_M2_ERR_NS_LEVEL;
    if (bpf_core_read(&pid, sizeof(pid), &task->pid) ||
        bpf_core_read(&tgid, sizeof(tgid), &task->tgid))
        err |= L3_M2_ERR_TASK_ID;
    ev->pid = pid;
    ev->tgid = tgid;
    err |= read_task_tail(ev, task);
    return err;
}

static __always_inline __u32 read_current_common(struct l3_m2_raw_event *ev)
{
    __u64 pt = bpf_get_current_pid_tgid();
    struct task_struct *task = (struct task_struct *)bpf_get_current_task_btf();

    ev->pid = (__u32)pt;
    ev->tgid = (__u32)(pt >> 32);
    return read_task_tail(ev, task);
}

static __always_inline int is_create_syscall(long id)
{
    return id == L3_M2_SYS_CLONE || id == L3_M2_SYS_FORK ||
           id == L3_M2_SYS_VFORK || id == L3_M2_SYS_CLONE3;
}

SEC("tracepoint/raw_syscalls/sys_enter")
int on_sys_enter(struct trace_event_raw_sys_enter *ctx)
{
    long id = ctx->id;
    __u32 mode;
    __u64 pt;
    __u32 pid;
    struct emit_ctx c;
    struct l3_m2_raw_event *ev;

    if (!is_create_syscall(id))
        return 0;
    mode = capture_mode();
    if (!mode)
        return 0;
    pt = bpf_get_current_pid_tgid();
    pid = (__u32)pt;
    if (mode == 2 && !is_tracked(pid))
        return 0;

    ev = ev_begin(&c, L3_M2_SYS_ENTER);
    if (!ev)
        return 0;
    ev->syscall_nr = (__u32)id;
    ev->arg0 = (__u64)ctx->args[0];
    ev->arg1 = (__u64)ctx->args[1];
    ev->err_bits = read_current_common(ev);
    ev_submit(&c, ev);
    return 0;
}

SEC("tracepoint/raw_syscalls/sys_exit")
int on_sys_exit(struct trace_event_raw_sys_exit *ctx)
{
    long id = ctx->id;
    __u32 mode;
    __u64 pt;
    __u32 pid;
    struct emit_ctx c;
    struct l3_m2_raw_event *ev;

    if (!is_create_syscall(id))
        return 0;
    mode = capture_mode();
    if (!mode)
        return 0;
    pt = bpf_get_current_pid_tgid();
    pid = (__u32)pt;
    if (mode == 2 && !is_tracked(pid))
        return 0;

    ev = ev_begin(&c, L3_M2_SYS_EXIT);
    if (!ev)
        return 0;
    ev->syscall_nr = (__u32)id;
    ev->ret = (__s64)ctx->ret;
    ev->err_bits = read_current_common(ev);
    ev_submit(&c, ev);
    return 0;
}

/* copy_process is the common creation path for fork/vfork/clone/clone3.
 * vfork on this kernel does not call the kernel_clone symbol (inlined). */
SEC("kprobe/copy_process")
int BPF_KPROBE(on_kernel_clone, void *p_pid, int p_trace, int p_node,
               struct kernel_clone_args *args)
{
    __u32 mode = capture_mode();
    __u64 pt;
    __u32 pid;
    __u32 err;
    struct emit_ctx c;
    struct l3_m2_raw_event *ev;

    if (!mode)
        return 0;
    pt = bpf_get_current_pid_tgid();
    pid = (__u32)pt;
    if (mode == 2 && !is_tracked(pid))
        return 0;

    ev = ev_begin(&c, L3_M2_KCLONE_ENTER);
    if (!ev)
        return 0;
    err = read_current_common(ev);
    if (!args) {
        err |= L3_M2_ERR_FLAGS | L3_M2_ERR_EXIT_SIGNAL;
    } else {
        __u64 flags = 0;
        __s32 exit_signal = 0;

        if (bpf_core_read(&flags, sizeof(flags), &args->flags))
            err |= L3_M2_ERR_FLAGS;
        if (bpf_core_read(&exit_signal, sizeof(exit_signal), &args->exit_signal))
            err |= L3_M2_ERR_EXIT_SIGNAL;
        ev->flags = flags;
        ev->exit_signal = exit_signal;
    }
    ev->err_bits = err;
    ev_submit(&c, ev);
    return 0;
}

SEC("kretprobe/copy_process")
int BPF_KRETPROBE(on_kernel_clone_ret, long ret)
{
    __u32 mode = capture_mode();
    __u64 pt;
    __u32 pid;
    struct emit_ctx c;
    struct l3_m2_raw_event *ev;

    if (!mode)
        return 0;
    pt = bpf_get_current_pid_tgid();
    pid = (__u32)pt;
    if (mode == 2 && !is_tracked(pid))
        return 0;

    ev = ev_begin(&c, L3_M2_KCLONE_RETURN);
    if (!ev)
        return 0;
    if (ret < 0 && ret > -4096) {
        /* ERR_PTR error code (e.g. -EINVAL) */
        ev->ret = (__s64)ret;
    } else if (ret != 0) {
        /* Success: return value is struct task_struct *; record child pid. */
        struct task_struct *child = (struct task_struct *)ret;
        __u32 cpid = 0;
        if (bpf_core_read(&cpid, sizeof(cpid), &child->pid) == 0)
            ev->ret = (__s64)cpid;
        else
            ev->ret = (__s64)ret;
    } else {
        ev->ret = 0;
    }
    ev->err_bits = read_current_common(ev);
    ev_submit(&c, ev);
    return 0;
}

SEC("raw_tp/sched_process_fork")
int BPF_PROG(on_sched_process_fork, struct task_struct *parent,
             struct task_struct *child)
{
    __u32 mode = capture_mode();
    __u32 err = 0;
    __u32 parent_pid = 0;
    __u32 child_pid = 0;
    __u32 child_tgid = 0;
    __u32 child_level = 0;
    int parent_pid_ok = 0;
    int child_pid_ok = 0;
    struct emit_ctx c;
    struct l3_m2_raw_event *ev;

    if (!mode)
        return 0;
    if (mode == 2) {
        if (parent &&
            bpf_core_read(&parent_pid, sizeof(parent_pid), &parent->pid) == 0) {
            parent_pid_ok = 1;
            if (!is_tracked(parent_pid))
                return 0;
        }
    }

    ev = ev_begin(&c, L3_M2_FORK);
    if (!ev)
        return 0;

    err = read_task_common(ev, parent);
    if (mode == 2 && !parent_pid_ok)
        err |= L3_M2_ERR_TASK_ID;

    if (!child) {
        err |= L3_M2_ERR_CHILD;
    } else {
        if (bpf_core_read(&child_pid, sizeof(child_pid), &child->pid) == 0)
            child_pid_ok = 1;
        else
            err |= L3_M2_ERR_CHILD;
        if (bpf_core_read(&child_tgid, sizeof(child_tgid), &child->tgid))
            err |= L3_M2_ERR_CHILD;
        if (bpf_core_read(ev->child_comm, sizeof(ev->child_comm),
                          &child->comm)) {
            err |= L3_M2_ERR_CHILD;
            ev->child_comm[0] = 0;
        }
        ev->child_comm[L3_M2_COMM_SIZE - 1] = 0;
        struct pid *ctp = 0;
        if (bpf_core_read(&ctp, sizeof(ctp), &child->thread_pid) || !ctp ||
            bpf_core_read(&child_level, sizeof(child_level), &ctp->level))
            err |= L3_M2_ERR_CHILD;
        ev->child_pid = child_pid;
        ev->child_tgid = child_tgid;
        ev->child_ns_level = child_level;
    }

    if (mode == 2 && child_pid_ok) {
        __u32 one = 1;
        if (bpf_map_update_elem(&tracked, &child_pid, &one, BPF_ANY) != 0)
            err |= L3_M2_ERR_MAP;
    }

    ev->err_bits = err;
    ev_submit(&c, ev);
    return 0;
}

SEC("raw_tp/sched_process_exec")
int BPF_PROG(on_sched_process_exec, struct task_struct *p, __u32 old_pid,
             struct linux_binprm *bprm)
{
    __u32 mode = capture_mode();
    __u32 err = 0;
    __u32 task_pid = 0;
    int task_pid_ok = 0;
    struct emit_ctx c;
    struct l3_m2_raw_event *ev;

    if (!mode)
        return 0;
    if (mode == 2 && p) {
        if (bpf_core_read(&task_pid, sizeof(task_pid), &p->pid) == 0) {
            task_pid_ok = 1;
            if (!is_tracked(task_pid))
                return 0;
        }
    }

    ev = ev_begin(&c, L3_M2_EXEC);
    if (!ev)
        return 0;
    err = read_task_common(ev, p);
    if (mode == 2 && !task_pid_ok)
        err |= L3_M2_ERR_TASK_ID;
    ev->old_pid = old_pid;

    if (!bprm) {
        err |= L3_M2_ERR_FILENAME;
    } else {
        const char *fn = 0;

        if (bpf_core_read(&fn, sizeof(fn), &bprm->filename) || !fn) {
            err |= L3_M2_ERR_FILENAME;
        } else if (read_string((char *)ev->filename, sizeof(ev->filename),
                               fn) != 0) {
            err |= L3_M2_ERR_FILENAME;
        }
    }
    ev->filename[L3_M2_FILENAME_SIZE - 1] = 0;
    ev->err_bits = err;
    ev_submit(&c, ev);
    return 0;
}

SEC("raw_tp/sched_process_exit")
int BPF_PROG(on_sched_process_exit, struct task_struct *p, __u64 group_dead_raw)
{
    __u32 mode = capture_mode();
    __u32 err = 0;
    __u32 task_pid = 0;
    int task_pid_ok = 0;
    struct emit_ctx c;
    struct l3_m2_raw_event *ev;

    if (!mode)
        return 0;
    if (mode == 2 && p) {
        if (bpf_core_read(&task_pid, sizeof(task_pid), &p->pid) == 0) {
            task_pid_ok = 1;
            if (!is_tracked(task_pid))
                return 0;
        }
    }

    ev = ev_begin(&c, L3_M2_EXIT);
    if (!ev)
        return 0;
    err = read_task_common(ev, p);
    if (mode == 2 && !task_pid_ok)
        err |= L3_M2_ERR_TASK_ID;
    ev->group_dead = (group_dead_raw & 0xff) ? 1 : 0;
    ev->err_bits = err;
    ev_submit(&c, ev);
    return 0;
}

char LICENSE[] SEC("license") = "GPL";
