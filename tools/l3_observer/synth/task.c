// SPDX-License-Identifier: GPL-2.0
/*
 * M2 synthetic producer modes for the L3 observer prototype.
 * Single binary, no network, no host state outside its own process tree.
 * Prints one JSON marker line on stdout where useful for test correlation.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

/* Matches struct clone_args (CLONE_ARGS_SIZE_VER2 == 88). */
struct cl_args {
    uint64_t flags;
    uint64_t pidfd;
    uint64_t child_tid;
    uint64_t parent_tid;
    uint64_t exit_signal;
    uint64_t stack;
    uint64_t stack_size;
    uint64_t tls;
    uint64_t set_tid;
    uint64_t set_tid_size;
    uint64_t cgroup;
};

static int wait_ok(pid_t pid)
{
    int st;

    while (waitpid(pid, &st, 0) < 0) {
        if (errno != EINTR)
            return -1;
    }
    if (!WIFEXITED(st) || WEXITSTATUS(st) != 0)
        return -1;
    return 0;
}

static int mode_fork(void)
{
    pid_t p = fork();

    if (p < 0)
        return 1;
    if (p == 0)
        _exit(0);
    if (wait_ok(p) != 0)
        return 1;
    printf("{\"mode\":\"fork\",\"ok\":true,\"child\":%d}\n", (int)p);
    fflush(stdout);
    return 0;
}

static int mode_clone3_bad(void)
{
    struct cl_args a;
    long r;
    int e;

    memset(&a, 0, sizeof(a));
    a.flags = 1ULL << 63;
    a.exit_signal = SIGCHLD;
    errno = 0;
    r = syscall(SYS_clone3, &a, sizeof(a));
    e = errno;
    printf("{\"mode\":\"clone3_bad\",\"ret\":%ld,\"errno\":%d,\"ok\":%s}\n",
           r, e, (r == -1 && e == EINVAL) ? "true" : "false");
    fflush(stdout);
    return (r == -1 && e == EINVAL) ? 0 : 1;
}

struct peer_arg {
    struct cl_args *args;
    atomic_int stop;
};

static void *peer_modifier(void *p)
{
    struct peer_arg *pa = p;

    while (!atomic_load_explicit(&pa->stop, memory_order_relaxed)) {
        __atomic_store_n(&pa->args->flags, 1ULL << 63, __ATOMIC_RELAXED);
        __atomic_store_n(&pa->args->flags, 0ULL, __ATOMIC_RELAXED);
    }
    return NULL;
}

static int mode_peer_modify(int loops)
{
    struct cl_args *args;
    struct peer_arg pa;
    pthread_t tid;
    long ok = 0, einval = 0, other = 0;
    int i;
    bool peer_started = false;

    if (loops <= 0)
        loops = 200;
    if (loops > 200000)
        loops = 200000;
    args = calloc(1, sizeof(*args));
    if (!args)
        return 1;
    args->exit_signal = SIGCHLD;
    memset(&pa, 0, sizeof(pa));
    pa.args = args;
    atomic_init(&pa.stop, 0);
    if (pthread_create(&tid, NULL, peer_modifier, &pa) != 0) {
        fprintf(stderr, "pthread_create failed\n");
    } else {
        peer_started = true;
    }

    for (i = 0; i < loops; i++) {
        long r;

        errno = 0;
        r = syscall(SYS_clone3, args, sizeof(*args));
        if (r == 0)
            _exit(0);
        if (r > 0) {
            ok++;
            (void)wait_ok((pid_t)r);
        } else if (errno == EINVAL) {
            einval++;
        } else if (errno == ENOSYS) {
            other++;
            break;
        } else {
            other++;
        }
    }
    if (peer_started) {
        atomic_store_explicit(&pa.stop, 1, memory_order_relaxed);
        pthread_join(tid, NULL);
    }
    printf("{\"mode\":\"peer_modify\",\"loops\":%d,\"ok\":%ld,"
           "\"einval\":%ld,\"other\":%ld,\"success\":%s}\n",
           loops, ok, einval, other,
           (ok > 0 && other == 0) ? "true" : "false");
    fflush(stdout);
    free(args);
    return (ok > 0 && other == 0) ? 0 : 1;
}

static int mode_vfork(void)
{
    pid_t p = vfork();

    if (p < 0)
        return 1;
    if (p == 0)
        _exit(0);
    if (wait_ok(p) != 0)
        return 1;
    printf("{\"mode\":\"vfork\",\"ok\":true,\"child\":%d}\n", (int)p);
    fflush(stdout);
    return 0;
}

static void *exec_worker(void *arg)
{
    (void)arg;
    usleep(20000);
    execl("/bin/true", "true", (char *)NULL);
    _exit(127);
    return NULL;
}

static int mode_pthread_exec(void)
{
    pthread_t tid;

    printf("{\"mode\":\"pthread_exec\",\"starting\":true}\n");
    fflush(stdout);
    if (pthread_create(&tid, NULL, exec_worker, NULL) != 0)
        return 1;
    for (;;)
        pause();
    return 0;
}

static int mode_pidns_reparent(void)
{
    pid_t p, c, g;
    int st;

    /* Phase 1: parent exits first; grandchild is reparented to the subreaper. */
    p = fork();
    if (p < 0)
        return 1;
    if (p == 0) {
        g = fork();
        if (g < 0)
            _exit(2);
        if (g == 0) {
            usleep(30000);
            _exit(0);
        }
        _exit(0);
    }
    if (wait_ok(p) != 0)
        return 1;
    /* Give the orphaned grandchild time to exit and be reaped. */
    usleep(120000);

    /* Phase 2: a new PID namespace; nested fork returns a namespace pid. */
    if (unshare(CLONE_NEWPID) != 0) {
        printf("{\"mode\":\"pidns_reparent\",\"ok\":false,"
               "\"stage\":\"unshare\",\"errno\":%d}\n", errno);
        fflush(stdout);
        return 1;
    }
    c = fork();
    if (c < 0) {
        printf("{\"mode\":\"pidns_reparent\",\"ok\":false,"
               "\"stage\":\"fork1\",\"errno\":%d}\n", errno);
        fflush(stdout);
        return 1;
    }
    if (c == 0) {
        g = fork();
        if (g < 0)
            _exit(3);
        if (g == 0) {
            usleep(10000);
            _exit(0);
        }
        if (wait_ok(g) != 0)
            _exit(4);
        _exit(0);
    }
    while (waitpid(c, &st, 0) < 0) {
        if (errno != EINTR)
            return 1;
    }
    if (!WIFEXITED(st) || WEXITSTATUS(st) != 0) {
        printf("{\"mode\":\"pidns_reparent\",\"ok\":false,"
               "\"stage\":\"wait1\",\"status\":%d}\n", st);
        fflush(stdout);
        return 1;
    }
    printf("{\"mode\":\"pidns_reparent\",\"ok\":true}\n");
    fflush(stdout);
    return 0;
}

static int mode_hold(int ms)
{
    if (ms <= 0)
        ms = 1000;
    printf("{\"mode\":\"hold\",\"ok\":true,\"ms\":%d}\n", ms);
    fflush(stdout);
    while (ms > 0) {
        int step = ms > 100 ? 100 : ms;
        usleep((useconds_t)step * 1000);
        ms -= step;
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 2) {
        fprintf(stderr,
                "usage: %s fork|clone3_bad|peer_modify [loops]|vfork|"
                "pthread_exec|pidns_reparent|hold [ms]\n",
                argv[0]);
        return 2;
    }
    if (strcmp(argv[1], "fork") == 0)
        return mode_fork();
    if (strcmp(argv[1], "clone3_bad") == 0)
        return mode_clone3_bad();
    if (strcmp(argv[1], "peer_modify") == 0)
        return mode_peer_modify(argc > 2 ? atoi(argv[2]) : 200);
    if (strcmp(argv[1], "vfork") == 0)
        return mode_vfork();
    if (strcmp(argv[1], "pthread_exec") == 0)
        return mode_pthread_exec();
    if (strcmp(argv[1], "pidns_reparent") == 0)
        return mode_pidns_reparent();
    if (strcmp(argv[1], "hold") == 0)
        return mode_hold(argc > 2 ? atoi(argv[2]) : 1000);
    fprintf(stderr, "unknown mode: %s\n", argv[1]);
    return 2;
}
