// SPDX-License-Identifier: GPL-2.0
/*
 * M2 independent watchdog / subreaper prototype.
 *
 * - PR_SET_CHILD_SUBREAPER
 * - optional gate: child waits pre-exec until --gate-file exists
 * - binds the child with pidfd_open after fork
 * - waits for child exit, deadline, or abort-fd readability
 * - kills the controlled root with pidfd_send_signal(SIGKILL), then
 *   kills/reaps all descendants until waitpid(-1) returns ECHILD
 *
 * cgroup.kill based fencing is deliberately NOT implemented in M2.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#ifndef SYS_pidfd_open
#define SYS_pidfd_open 434
#endif
#ifndef SYS_pidfd_send_signal
#define SYS_pidfd_send_signal 424
#endif

static volatile sig_atomic_t g_stop_sig;

static void on_signal(int sig)
{
    g_stop_sig = sig;
}

static uint64_t now_ms(void)
{
    struct timespec ts;

    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000 + (uint64_t)ts.tv_nsec / 1000000;
}

static void kill_one(pid_t pid)
{
    int pfd;

    if (pid <= 0 || pid == getpid())
        return;
    pfd = (int)syscall(SYS_pidfd_open, pid, 0);
    if (pfd >= 0) {
        (void)syscall(SYS_pidfd_send_signal, pfd, SIGKILL, NULL, 0);
        close(pfd);
        return;
    }
    (void)kill(pid, SIGKILL);
}

static void kill_direct_children(void)
{
    char path[128];
    FILE *f;
    int pids[4096];
    int n = 0, i;
    pid_t self = getpid();

    snprintf(path, sizeof(path), "/proc/%d/task/%d/children", (int)self,
             (int)self);
    f = fopen(path, "r");
    if (!f)
        return;
    while (n < (int)(sizeof(pids) / sizeof(pids[0])) &&
           fscanf(f, "%d", &pids[n]) == 1)
        n++;
    fclose(f);
    for (i = 0; i < n; i++)
        kill_one((pid_t)pids[i]);
}

static void record_reap(pid_t pid, int status, pid_t child_pid, bool *root_reaped,
                        int *root_status, uint64_t *reaped)
{
    (*reaped)++;
    if (pid == child_pid && !*root_reaped) {
        *root_reaped = true;
        *root_status = status;
    }
}

/* Returns -1 when waitpid(-1) reports ECHILD, 0 otherwise. */
static int reap_nonblock(pid_t child_pid, bool *root_reaped, int *root_status,
                         uint64_t *reaped)
{
    for (;;) {
        int status;
        pid_t p = waitpid(-1, &status, WNOHANG);

        if (p > 0) {
            record_reap(p, status, child_pid, root_reaped, root_status, reaped);
            continue;
        }
        if (p == 0)
            return 0;
        if (errno == EINTR)
            continue;
        if (errno == ECHILD)
            return -1;
        return 0;
    }
}

static void usage(const char *argv0)
{
    fprintf(stderr,
            "usage: %s --deadline-ms N [--abort-fd FD] [--out PATH] "
            "[--pidfile PATH] [--gate-file PATH] -- CMD [ARGS...]\n",
            argv0);
}

int main(int argc, char **argv)
{
    static const struct option opts[] = {
        {"deadline-ms", required_argument, NULL, 't'},
        {"abort-fd", required_argument, NULL, 'a'},
        {"out", required_argument, NULL, 'o'},
        {"pidfile", required_argument, NULL, 'p'},
        {"gate-file", required_argument, NULL, 'g'},
        {"help", no_argument, NULL, 'h'},
        {NULL, 0, NULL, 0},
    };
    int deadline_ms = 0;
    int abort_fd = -1;
    const char *out_path = NULL;
    const char *pidfile = NULL;
    const char *gate_file = NULL;
    int gate_pipe[2] = {-1, -1};
    int opt;
    pid_t child_pid = -1;
    int pidfd = -1;
    bool root_reaped = false;
    int root_status = 0;
    uint64_t reaped = 0;
    bool timed_out = false;
    bool abort_triggered = false;
    bool cleanup_confirmed = false;
    uint64_t start_ms;
    uint64_t elapsed_ms;
    int exit_code = -1;
    int term_sig = -1;

    while ((opt = getopt_long(argc, argv, "+t:a:o:p:g:h", opts, NULL)) != -1) {
        switch (opt) {
        case 't':
            deadline_ms = atoi(optarg);
            break;
        case 'a':
            abort_fd = atoi(optarg);
            break;
        case 'o':
            out_path = optarg;
            break;
        case 'p':
            pidfile = optarg;
            break;
        case 'g':
            gate_file = optarg;
            break;
        case 'h':
            usage(argv[0]);
            return 0;
        default:
            usage(argv[0]);
            return 2;
        }
    }
    if (deadline_ms <= 0 || abort_fd < -1 || optind >= argc) {
        usage(argv[0]);
        return 2;
    }

    start_ms = now_ms();
    {
        struct sigaction sa;
        memset(&sa, 0, sizeof(sa));
        sa.sa_handler = on_signal;
        sigemptyset(&sa.sa_mask);
        sigaction(SIGINT, &sa, NULL);
        sigaction(SIGTERM, &sa, NULL);
    }
    if (prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0) {
        fprintf(stderr, "PR_SET_CHILD_SUBREAPER: %s\n", strerror(errno));
        return 1;
    }
    if (gate_file && pipe2(gate_pipe, O_CLOEXEC) != 0) {
        fprintf(stderr, "pipe2: %s\n", strerror(errno));
        return 1;
    }

    child_pid = fork();
    if (child_pid < 0) {
        fprintf(stderr, "fork: %s\n", strerror(errno));
        return 1;
    }
    if (child_pid == 0) {
        if (gate_file) {
            char ch;
            ssize_t r;

            close(gate_pipe[1]);
            do {
                r = read(gate_pipe[0], &ch, 1);
            } while (r < 0 && errno == EINTR);
            close(gate_pipe[0]);
            if (r != 1)
                _exit(125);
        }
        execvp(argv[optind], &argv[optind]);
        fprintf(stderr, "watchdog exec %s: %s\n", argv[optind], strerror(errno));
        _exit(127);
    }
    if (gate_file)
        close(gate_pipe[0]);

    pidfd = (int)syscall(SYS_pidfd_open, child_pid, 0);
    if (pidfd < 0) {
        fprintf(stderr, "pidfd_open: %s\n", strerror(errno));
        (void)kill(child_pid, SIGKILL);
    }

    if (pidfile) {
        int fd = open(pidfile, O_WRONLY | O_CREAT | O_TRUNC, 0600);
        char buf[64];
        int len = snprintf(buf, sizeof(buf), "%d\n", (int)child_pid);

        if (fd < 0) {
            fprintf(stderr, "pidfile %s: %s\n", pidfile, strerror(errno));
            abort_triggered = true;
        } else {
            if (write(fd, buf, (size_t)len) != len)
                abort_triggered = true;
            close(fd);
        }
    }

    /* Optional gate: wait until the controller creates --gate-file. */
    if (gate_file && !abort_triggered) {
        while (access(gate_file, F_OK) != 0) {
            uint64_t elapsed = now_ms() - start_ms;

            if (g_stop_sig) {
                abort_triggered = true;
                break;
            }
            if (elapsed >= (uint64_t)deadline_ms) {
                timed_out = true;
                break;
            }
            if (abort_fd >= 0) {
                struct pollfd af = {.fd = abort_fd, .events = POLLIN};
                int pr = poll(&af, 1, 5);

                if (pr > 0 && (af.revents & (POLLIN | POLLHUP | POLLERR))) {
                    abort_triggered = true;
                    break;
                }
                if (pr < 0 && errno != EINTR) {
                    abort_triggered = true;
                    break;
                }
            } else {
                usleep(2000);
            }
        }
        if (!timed_out && !abort_triggered) {
            char ch = 'G';

            if (write(gate_pipe[1], &ch, 1) != 1)
                abort_triggered = true;
        }
        close(gate_pipe[1]);
        gate_pipe[1] = -1;
    }

    /* Wait for root exit, deadline, or abort. */
    while (!timed_out && !abort_triggered && !root_reaped) {
        uint64_t elapsed = now_ms() - start_ms;
        uint64_t rem;
        struct pollfd pfds[2];
        int nfds = 0;
        int timeout_ms;

        reap_nonblock(child_pid, &root_reaped, &root_status, &reaped);
        if (root_reaped)
            break;
        if (g_stop_sig) {
            abort_triggered = true;
            break;
        }
        if (elapsed >= (uint64_t)deadline_ms) {
            timed_out = true;
            break;
        }
        rem = (uint64_t)deadline_ms - elapsed;
        timeout_ms = rem > 20 ? 20 : (int)rem;
        if (timeout_ms < 1)
            timeout_ms = 1;
        if (pidfd >= 0) {
            pfds[nfds].fd = pidfd;
            pfds[nfds].events = POLLIN;
            pfds[nfds].revents = 0;
            nfds++;
        }
        if (abort_fd >= 0) {
            pfds[nfds].fd = abort_fd;
            pfds[nfds].events = POLLIN;
            pfds[nfds].revents = 0;
            nfds++;
        }
        if (nfds > 0) {
            int pr = poll(pfds, (nfds_t)nfds, timeout_ms);

            if (pr > 0) {
                int i;

                for (i = 0; i < nfds; i++) {
                    if (pfds[i].fd == abort_fd &&
                        (pfds[i].revents & (POLLIN | POLLHUP | POLLERR)))
                        abort_triggered = true;
                }
            } else if (pr < 0 && errno != EINTR) {
                abort_triggered = true;
            }
        } else {
            usleep((useconds_t)(timeout_ms * 1000));
        }
    }
    reap_nonblock(child_pid, &root_reaped, &root_status, &reaped);

    /* Fence + reap all descendants until ECHILD (bounded to avoid hang). */
    if (!root_reaped) {
        if (pidfd >= 0)
            (void)syscall(SYS_pidfd_send_signal, pidfd, SIGKILL, NULL, 0);
        (void)kill(child_pid, SIGKILL);
    }
    {
        uint64_t cleanup_deadline = now_ms() + 10000;

        for (;;) {
            int rr;

            kill_direct_children();
            rr = reap_nonblock(child_pid, &root_reaped, &root_status, &reaped);
            if (rr < 0) {
                cleanup_confirmed = true;
                break;
            }
            if (now_ms() > cleanup_deadline)
                break;
            usleep(1000);
        }
        if (!root_reaped)
            cleanup_confirmed = false;
    }

    elapsed_ms = now_ms() - start_ms;
    if (root_reaped) {
        if (WIFEXITED(root_status)) {
            exit_code = WEXITSTATUS(root_status);
            term_sig = -1;
        } else if (WIFSIGNALED(root_status)) {
            term_sig = WTERMSIG(root_status);
            exit_code = -1;
        }
    }

    {
        FILE *out = stdout;

        if (out_path) {
            out = fopen(out_path, "w");
            if (!out) {
                fprintf(stderr, "out %s: %s\n", out_path, strerror(errno));
                return 1;
            }
        }
        fprintf(out, "{\"schema\":2,\"child_pid\":%d,\"exit_code\":",
                (int)child_pid);
        if (exit_code >= 0)
            fprintf(out, "%d", exit_code);
        else
            fputs("null", out);
        fputs(",\"signal\":", out);
        if (term_sig >= 0)
            fprintf(out, "%d", term_sig);
        else
            fputs("null", out);
        fprintf(out,
                ",\"timed_out\":%s,\"abort_triggered\":%s,"
                "\"reaped\":%llu,\"elapsed_ms\":%llu,"
                "\"cleanup_confirmed\":%s}\n",
                timed_out ? "true" : "false",
                abort_triggered ? "true" : "false",
                (unsigned long long)reaped, (unsigned long long)elapsed_ms,
                cleanup_confirmed ? "true" : "false");
        if (out_path) {
            fflush(out);
            fsync(fileno(out));
            fclose(out);
        }
    }
    if (pidfd >= 0)
        close(pidfd);
    return cleanup_confirmed ? 0 : 1;
}
