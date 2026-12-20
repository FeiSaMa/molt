// SPDX-License-Identifier: GPL-2.0
/* M4a synthetic bypass-path stimulus: writev, sendmmsg, nonblock connect,
 * SCM_RIGHTS fd import, and CLONE_FILES shared-fd thread scenarios.
 *
 * Every mode sends exactly one complete HTTP/1.1 POST over loopback TCP and
 * prints a one-line JSON summary.  The task comm is forced to "producer" so
 * the socket observer's producer filter applies. */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/sendfile.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <unistd.h>

static void ensure_producer_comm(void)
{
    prctl(PR_SET_NAME, "producer", 0, 0, 0);
}

static pid_t gettid_compat(void)
{
    return (pid_t)syscall(SYS_gettid);
}

static int connect_loopback(int port)
{
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in sa;

    if (fd < 0)
        return -1;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)port);
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(fd, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        int e = errno;
        close(fd);
        errno = e;
        return -1;
    }
    return fd;
}

static int build_post(char *req, size_t cap, const char *body, size_t *total)
{
    size_t blen = strlen(body);
    int rlen = snprintf(req, cap,
                        "POST /l3 HTTP/1.1\r\n"
                        "Host: 127.0.0.1\r\n"
                        "Content-Type: text/plain\r\n"
                        "Content-Length: %zu\r\n"
                        "Connection: close\r\n\r\n%s",
                        blen, body);
    if (rlen < 0 || (size_t)rlen >= cap)
        return -1;
    *total = (size_t)rlen;
    return 0;
}

static int read_response(int fd)
{
    char resp[512];
    size_t got = 0;
    ssize_t n;
    struct timeval tv = {.tv_sec = 5, .tv_usec = 0};

    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    while (got < sizeof(resp) - 1 &&
           (n = recv(fd, resp + got, sizeof(resp) - 1 - got, 0)) > 0)
        got += (size_t)n;
    resp[got] = 0;
    return strncmp(resp, "HTTP/1.1 ", 9) == 0 ? atoi(resp + 9) : 0;
}

static int send_all_blocking(int fd, const char *buf, size_t total)
{
    size_t off = 0;
    while (off < total) {
        ssize_t n = send(fd, buf + off, total - off, MSG_NOSIGNAL);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            return -1;
        }
        off += (size_t)n;
    }
    return 0;
}

static int mode_writev(int port, const char *body)
{
    char req[1024];
    size_t total;
    int fd, status;
    struct iovec iov[3];
    size_t n1, n2;

    if (build_post(req, sizeof(req), body, &total) != 0) {
        printf("{\"mode\":\"writev\",\"ok\":false,\"error\":\"request_too_large\"}\n");
        return 1;
    }
    fd = connect_loopback(port);
    if (fd < 0) {
        printf("{\"mode\":\"writev\",\"ok\":false,\"errno\":%d,\"port\":%d}\n",
               errno, port);
        return 1;
    }
    n1 = total / 3;
    n2 = (total * 2) / 3;
    iov[0].iov_base = req;
    iov[0].iov_len = n1;
    iov[1].iov_base = req + n1;
    iov[1].iov_len = n2 - n1;
    iov[2].iov_base = req + n2;
    iov[2].iov_len = total - n2;
    ssize_t wrote = writev(fd, iov, 3);
    int ok = (wrote == (ssize_t)total);
    status = ok ? read_response(fd) : 0;
    close(fd);
    ok = ok && status == 200;
    printf("{\"mode\":\"writev\",\"ok\":%s,\"bytes\":%zu,\"iov_cnt\":3,"
           "\"status\":%d,\"port\":%d,\"pid\":%d}\n",
           ok ? "true" : "false", total, status, port, (int)getpid());
    return ok ? 0 : 1;
}

static int mode_sendmmsg(int port, const char *body)
{
    char req[1024];
    size_t total;
    int fd, status;

    if (build_post(req, sizeof(req), body, &total) != 0) {
        printf("{\"mode\":\"sendmmsg\",\"ok\":false,\"error\":\"request_too_large\"}\n");
        return 1;
    }
    fd = connect_loopback(port);
    if (fd < 0) {
        printf("{\"mode\":\"sendmmsg\",\"ok\":false,\"errno\":%d,\"port\":%d}\n",
               errno, port);
        return 1;
    }
    struct iovec iov = {.iov_base = req, .iov_len = total};
    struct mmsghdr msg;
    memset(&msg, 0, sizeof(msg));
    msg.msg_hdr.msg_iov = &iov;
    msg.msg_hdr.msg_iovlen = 1;
    msg.msg_hdr.msg_name = NULL;
    msg.msg_hdr.msg_namelen = 0;
    int sent = sendmmsg(fd, &msg, 1, MSG_NOSIGNAL);
    int ok = (sent == 1 && msg.msg_len == (unsigned int)total);
    status = ok ? read_response(fd) : 0;
    close(fd);
    ok = ok && status == 200;
    printf("{\"mode\":\"sendmmsg\",\"ok\":%s,\"bytes\":%zu,\"status\":%d,"
           "\"port\":%d,\"pid\":%d}\n",
           ok ? "true" : "false", total, status, port, (int)getpid());
    return ok ? 0 : 1;
}

static int wait_writable(int fd, short events)
{
    struct pollfd p = {.fd = fd, .events = events};
    int r;
    do {
        r = poll(&p, 1, 5000);
    } while (r < 0 && errno == EINTR);
    if (r <= 0)
        return -1;
    if (p.revents & (POLLERR | POLLHUP | POLLNVAL))
        return -1;
    return 0;
}

static int mode_nonblock(int port, const char *body)
{
    char req[1024];
    size_t total, off = 0;
    int fd, soerr = 0, status = 0, eainprogress = 0;
    socklen_t slen = sizeof(soerr);
    struct sockaddr_in sa;

    if (build_post(req, sizeof(req), body, &total) != 0) {
        printf("{\"mode\":\"nonblock\",\"ok\":false,\"error\":\"request_too_large\"}\n");
        return 1;
    }
    fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
    if (fd < 0) {
        printf("{\"mode\":\"nonblock\",\"ok\":false,\"errno\":%d,\"port\":%d}\n",
               errno, port);
        return 1;
    }
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)port);
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(fd, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        if (errno == EINPROGRESS) {
            eainprogress = 1;
        } else {
            int e = errno;
            close(fd);
            printf("{\"mode\":\"nonblock\",\"ok\":false,\"errno\":%d,\"port\":%d}\n",
                   e, port);
            return 1;
        }
        if (wait_writable(fd, POLLOUT) != 0) {
            close(fd);
            printf("{\"mode\":\"nonblock\",\"ok\":false,\"error\":\"poll_timeout\",\"port\":%d}\n",
                   port);
            return 1;
        }
        if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &soerr, &slen) != 0)
            soerr = errno;
        if (soerr != 0) {
            close(fd);
            printf("{\"mode\":\"nonblock\",\"ok\":false,\"so_error\":%d,\"port\":%d}\n",
                   soerr, port);
            return 1;
        }
    }
    while (off < total) {
        ssize_t n = send(fd, req + off, total - off, MSG_NOSIGNAL);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                if (wait_writable(fd, POLLOUT) != 0) {
                    close(fd);
                    printf("{\"mode\":\"nonblock\",\"ok\":false,\"error\":\"send_poll_timeout\",\"port\":%d}\n",
                           port);
                    return 1;
                }
                continue;
            }
            int e = errno;
            close(fd);
            printf("{\"mode\":\"nonblock\",\"ok\":false,\"errno\":%d,\"port\":%d}\n",
                   e, port);
            return 1;
        }
        off += (size_t)n;
    }
    int fl = fcntl(fd, F_GETFL, 0);
    if (fl >= 0)
        fcntl(fd, F_SETFL, fl & ~O_NONBLOCK);
    status = read_response(fd);
    close(fd);
    int ok = (off == total && status == 200 && soerr == 0);
    printf("{\"mode\":\"nonblock\",\"ok\":%s,\"bytes\":%zu,\"eainprogress\":%s,"
           "\"so_error\":%d,\"status\":%d,\"port\":%d,\"pid\":%d}\n",
           ok ? "true" : "false", total,
           eainprogress ? "true" : "false", soerr, status, port,
           (int)getpid());
    return ok ? 0 : 1;
}

static int mode_scm_rights(int port, const char *body)
{
    char req[1024];
    size_t total;
    int fd, sv[2], status = 0, wstatus = 0;
    pid_t pid;

    if (build_post(req, sizeof(req), body, &total) != 0) {
        printf("{\"mode\":\"scm_rights\",\"ok\":false,\"error\":\"request_too_large\"}\n");
        return 1;
    }
    fd = connect_loopback(port);
    if (fd < 0) {
        printf("{\"mode\":\"scm_rights\",\"ok\":false,\"errno\":%d,\"port\":%d}\n",
               errno, port);
        return 1;
    }
    if (socketpair(AF_UNIX, SOCK_DGRAM, 0, sv) != 0) {
        int e = errno;
        close(fd);
        printf("{\"mode\":\"scm_rights\",\"ok\":false,\"errno\":%d,\"error\":\"socketpair\"}\n",
               e);
        return 1;
    }
    fflush(stdout);
    pid = fork();
    if (pid < 0) {
        int e = errno;
        close(fd);
        close(sv[0]);
        close(sv[1]);
        printf("{\"mode\":\"scm_rights\",\"ok\":false,\"errno\":%d,\"error\":\"fork_failed\"}\n",
               e);
        return 1;
    }
    if (pid == 0) {
        close(sv[1]);
        close(fd);
        char cbuf[CMSG_SPACE(sizeof(int))];
        char dummy[1];
        struct iovec iov = {.iov_base = dummy, .iov_len = sizeof(dummy)};
        struct msghdr mh;
        memset(&mh, 0, sizeof(mh));
        mh.msg_iov = &iov;
        mh.msg_iovlen = 1;
        mh.msg_control = cbuf;
        mh.msg_controllen = sizeof(cbuf);
        if (recvmsg(sv[0], &mh, 0) <= 0)
            _exit(2);
        struct cmsghdr *cm = CMSG_FIRSTHDR(&mh);
        if (!cm || cm->cmsg_level != SOL_SOCKET ||
            cm->cmsg_type != SCM_RIGHTS ||
            cm->cmsg_len != CMSG_LEN(sizeof(int)))
            _exit(3);
        int tfd = -1;
        memcpy(&tfd, CMSG_DATA(cm), sizeof(tfd));
        int ok = (send_all_blocking(tfd, req, total) == 0);
        int st = ok ? read_response(tfd) : 0;
        close(tfd);
        close(sv[0]);
        _exit((ok && st == 200) ? 0 : 1);
    }
    close(sv[0]);
    {
        char cbuf[CMSG_SPACE(sizeof(int))];
        char dummy = 'x';
        struct iovec iov = {.iov_base = &dummy, .iov_len = 1};
        struct msghdr mh;
        memset(&mh, 0, sizeof(mh));
        memset(cbuf, 0, sizeof(cbuf));
        mh.msg_iov = &iov;
        mh.msg_iovlen = 1;
        mh.msg_control = cbuf;
        mh.msg_controllen = sizeof(cbuf);
        struct cmsghdr *cm = CMSG_FIRSTHDR(&mh);
        cm->cmsg_level = SOL_SOCKET;
        cm->cmsg_type = SCM_RIGHTS;
        cm->cmsg_len = CMSG_LEN(sizeof(int));
        memcpy(CMSG_DATA(cm), &fd, sizeof(int));
        if (sendmsg(sv[1], &mh, 0) != 1) {
            int e = errno;
            close(fd);
            close(sv[1]);
            kill(pid, SIGKILL);
            waitpid(pid, &wstatus, 0);
            printf("{\"mode\":\"scm_rights\",\"ok\":false,\"errno\":%d,"
                   "\"error\":\"sendmsg_failed\"}\n", e);
            return 1;
        }
    }
    close(fd);
    close(sv[1]);
    while (waitpid(pid, &wstatus, 0) < 0 && errno == EINTR)
        ;
    status = WIFEXITED(wstatus) ? WEXITSTATUS(wstatus) : -1;
    int ok = (status == 0);
    printf("{\"mode\":\"scm_rights\",\"ok\":%s,\"bytes\":%zu,\"status\":%d,"
           "\"port\":%d,\"parent_pid\":%d,\"child_pid\":%d}\n",
           ok ? "true" : "false", total, status, port, (int)getpid(), (int)pid);
    return ok ? 0 : 1;
}

struct clone_ctx {
    int port;
    int fd;
    const char *req;
    size_t total;
    int send_ok;
    int status;
    pid_t sender_tid;
};

static void *clone_sender(void *arg)
{
    struct clone_ctx *ctx = arg;
    ctx->sender_tid = gettid_compat();
    int ok = (send_all_blocking(ctx->fd, ctx->req, ctx->total) == 0);
    ctx->status = ok ? read_response(ctx->fd) : 0;
    ctx->send_ok = ok && ctx->status == 200;
    return NULL;
}

static int mode_clone_files(int port, const char *body)
{
    char req[1024];
    size_t total;
    int fd, status = 0;
    pthread_t th;
    struct clone_ctx ctx;

    if (build_post(req, sizeof(req), body, &total) != 0) {
        printf("{\"mode\":\"clone_files\",\"ok\":false,\"error\":\"request_too_large\"}\n");
        return 1;
    }
    pid_t connect_tid = gettid_compat();
    fd = connect_loopback(port);
    if (fd < 0) {
        printf("{\"mode\":\"clone_files\",\"ok\":false,\"errno\":%d,\"port\":%d}\n",
               errno, port);
        return 1;
    }
    memset(&ctx, 0, sizeof(ctx));
    ctx.port = port;
    ctx.fd = fd;
    ctx.req = req;
    ctx.total = total;
    ctx.sender_tid = -1;
    if (pthread_create(&th, NULL, clone_sender, &ctx) != 0) {
        close(fd);
        printf("{\"mode\":\"clone_files\",\"ok\":false,\"error\":\"pthread_create\"}\n");
        return 1;
    }
    pthread_join(th, NULL);
    close(fd);
    status = ctx.status;
    int ok = ctx.send_ok;
    printf("{\"mode\":\"clone_files\",\"ok\":%s,\"bytes\":%zu,\"status\":%d,"
           "\"port\":%d,\"tgid\":%d,\"connect_tid\":%d,\"send_tid\":%d}\n",
           ok ? "true" : "false", total, status, port, (int)getpid(),
           (int)connect_tid, (int)ctx.sender_tid);
    return ok ? 0 : 1;
}


static int connect_loopback6(int port)
{
    int fd = socket(AF_INET6, SOCK_STREAM, 0);
    struct sockaddr_in6 sa6;

    if (fd < 0)
        return -1;
    memset(&sa6, 0, sizeof(sa6));
    sa6.sin6_family = AF_INET6;
    sa6.sin6_port = htons((uint16_t)port);
    sa6.sin6_addr = in6addr_loopback;
    if (connect(fd, (struct sockaddr *)&sa6, sizeof(sa6)) != 0) {
        int e = errno;
        close(fd);
        errno = e;
        return -1;
    }
    return fd;
}

static int mode_ipv6(int port, const char *body)
{
    char req[1024];
    size_t total;
    int fd, status;

    if (build_post(req, sizeof(req), body, &total) != 0) {
        printf("{\"mode\":\"ipv6\",\"ok\":false,\"error\":\"request_too_large\"}\n");
        return 1;
    }
    fd = connect_loopback6(port);
    if (fd < 0) {
        printf("{\"mode\":\"ipv6\",\"ok\":false,\"errno\":%d,\"port\":%d}\n",
               errno, port);
        return 1;
    }
    int ok = (send_all_blocking(fd, req, total) == 0);
    status = ok ? read_response(fd) : 0;
    close(fd);
    ok = ok && status == 200;
    printf("{\"mode\":\"ipv6\",\"ok\":%s,\"bytes\":%zu,\"status\":%d,"
           "\"port\":%d,\"pid\":%d}\n",
           ok ? "true" : "false", total, status, port, (int)getpid());
    return ok ? 0 : 1;
}

static int mode_sendfile(int port, const char *body)
{
    char req[1024];
    char path[] = "/tmp/l3-sendfile-XXXXXX";
    size_t total, written = 0;
    int fd, ffd, status;
    off_t off = 0;

    if (build_post(req, sizeof(req), body, &total) != 0) {
        printf("{\"mode\":\"sendfile\",\"ok\":false,\"error\":\"request_too_large\"}\n");
        return 1;
    }
    ffd = mkstemp(path);
    if (ffd < 0) {
        printf("{\"mode\":\"sendfile\",\"ok\":false,\"errno\":%d,"
               "\"error\":\"mkstemp\"}\n", errno);
        return 1;
    }
    unlink(path);
    while (written < total) {
        ssize_t n = write(ffd, req + written, total - written);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            close(ffd);
            printf("{\"mode\":\"sendfile\",\"ok\":false,\"errno\":%d,"
                   "\"error\":\"tempfile_write\"}\n", errno);
            return 1;
        }
        written += (size_t)n;
    }
    if (lseek(ffd, 0, SEEK_SET) < 0) {
        close(ffd);
        printf("{\"mode\":\"sendfile\",\"ok\":false,\"errno\":%d,"
               "\"error\":\"lseek\"}\n", errno);
        return 1;
    }
    fd = connect_loopback(port);
    if (fd < 0) {
        int e = errno;
        close(ffd);
        printf("{\"mode\":\"sendfile\",\"ok\":false,\"errno\":%d,\"port\":%d}\n",
               e, port);
        return 1;
    }
    size_t sent = 0;
    int send_errno = 0;
    while (sent < total) {
        ssize_t n = sendfile(fd, ffd, &off, total - sent);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            send_errno = errno;
            break;
        }
        if (n == 0)
            break;
        sent += (size_t)n;
    }
    close(ffd);
    int ok = (sent == total && send_errno == 0);
    status = ok ? read_response(fd) : 0;
    close(fd);
    ok = ok && status == 200;
    printf("{\"mode\":\"sendfile\",\"ok\":%s,\"bytes\":%zu,\"sent\":%zu,"
           "\"copy_errno\":%d,\"status\":%d,\"port\":%d,\"pid\":%d}\n",
           ok ? "true" : "false", total, sent, send_errno, status, port,
           (int)getpid());
    return ok ? 0 : 1;
}

static int mode_splice(int port, const char *body)
{
    char req[1024];
    size_t total, written = 0, sent = 0;
    int fd, status, pfd[2], pipe_errno = 0, spl_errno = 0;

    if (build_post(req, sizeof(req), body, &total) != 0) {
        printf("{\"mode\":\"splice\",\"ok\":false,\"error\":\"request_too_large\"}\n");
        return 1;
    }
    if (pipe(pfd) != 0) {
        printf("{\"mode\":\"splice\",\"ok\":false,\"errno\":%d,"
               "\"error\":\"pipe\"}\n", errno);
        return 1;
    }
    while (written < total) {
        ssize_t n = write(pfd[1], req + written, total - written);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            pipe_errno = errno;
            break;
        }
        written += (size_t)n;
    }
    close(pfd[1]);
    fd = connect_loopback(port);
    if (fd < 0) {
        int e = errno;
        close(pfd[0]);
        printf("{\"mode\":\"splice\",\"ok\":false,\"errno\":%d,\"port\":%d}\n",
               e, port);
        return 1;
    }
    if (pipe_errno == 0 && written == total) {
        while (sent < total) {
            ssize_t n = splice(pfd[0], NULL, fd, NULL, total - sent, 0);
            if (n < 0) {
                if (errno == EINTR)
                    continue;
                spl_errno = errno;
                break;
            }
            if (n == 0)
                break;
            sent += (size_t)n;
        }
    }
    close(pfd[0]);
    int ok = (written == total && pipe_errno == 0 &&
              sent == total && spl_errno == 0);
    status = ok ? read_response(fd) : 0;
    close(fd);
    ok = ok && status == 200;
    printf("{\"mode\":\"splice\",\"ok\":%s,\"bytes\":%zu,\"sent\":%zu,"
           "\"pipe_errno\":%d,\"splice_errno\":%d,\"status\":%d,"
           "\"port\":%d,\"pid\":%d}\n",
           ok ? "true" : "false", total, sent, pipe_errno, spl_errno, status,
           port, (int)getpid());
    return ok ? 0 : 1;
}

struct l3_uring_params_min {
    unsigned int sq_entries;
    unsigned int cq_entries;
    unsigned int flags;
    unsigned int sq_thread_cpu;
    unsigned int sq_thread_idle;
    unsigned int features;
    unsigned int wq_fd;
    unsigned int resv[3];
    unsigned char pad[128];
};

static int mode_io_uring_probe(void)
{
    struct l3_uring_params_min p;
    long fd, sqpoll_fd;
    int setup_errno, sqpoll_errno;

    memset(&p, 0, sizeof(p));
    errno = 0;
    fd = syscall(425 /* io_uring_setup */, 2, &p);
    setup_errno = fd < 0 ? errno : 0;
    if (fd >= 0)
        close((int)fd);

    memset(&p, 0, sizeof(p));
    p.flags = 2 /* IORING_SETUP_SQPOLL */;
    errno = 0;
    sqpoll_fd = syscall(425 /* io_uring_setup */, 2, &p);
    sqpoll_errno = sqpoll_fd < 0 ? errno : 0;
    if (sqpoll_fd >= 0)
        close((int)sqpoll_fd);

    printf("{\"mode\":\"io_uring_probe\",\"ok\":true,"
           "\"setup_fd\":%ld,\"setup_errno\":%d,"
           "\"sqpoll_fd\":%ld,\"sqpoll_errno\":%d,"
           "\"pid\":%d}\n",
           fd >= 0 ? fd : -1L, setup_errno,
           sqpoll_fd >= 0 ? sqpoll_fd : -1L, sqpoll_errno, (int)getpid());
    return 0;
}

int main(int argc, char **argv)
{
    ensure_producer_comm();
    if (argc < 2) {
        fprintf(stderr,
                "usage: %s writev|sendmmsg|nonblock|scm_rights|clone_files|"
                "ipv6|sendfile|splice --port P [--body TEXT]\n"
                "       %s io_uring_probe\n",
                argv[0], argv[0]);
        return 2;
    }
    const char *mode = argv[1];
    int port = -1;
    const char *body = "hello-l3-m4b";
    for (int i = 2; i < argc; i++) {
        if (strcmp(argv[i], "--port") == 0 && i + 1 < argc)
            port = atoi(argv[++i]);
        else if (strcmp(argv[i], "--body") == 0 && i + 1 < argc)
            body = argv[++i];
        else {
            fprintf(stderr, "unknown argument: %s\n", argv[i]);
            return 2;
        }
    }
    if (strcmp(mode, "io_uring_probe") == 0)
        return mode_io_uring_probe();
    if (port <= 0 || port > 65535) {
        fprintf(stderr, "invalid --port\n");
        return 2;
    }
    if (strcmp(mode, "writev") == 0)
        return mode_writev(port, body);
    if (strcmp(mode, "sendmmsg") == 0)
        return mode_sendmmsg(port, body);
    if (strcmp(mode, "nonblock") == 0)
        return mode_nonblock(port, body);
    if (strcmp(mode, "scm_rights") == 0)
        return mode_scm_rights(port, body);
    if (strcmp(mode, "clone_files") == 0)
        return mode_clone_files(port, body);
    if (strcmp(mode, "ipv6") == 0)
        return mode_ipv6(port, body);
    if (strcmp(mode, "sendfile") == 0)
        return mode_sendfile(port, body);
    if (strcmp(mode, "splice") == 0)
        return mode_splice(port, body);
    fprintf(stderr, "unknown mode: %s\n", mode);
    return 2;
}
