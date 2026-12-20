// SPDX-License-Identifier: GPL-2.0
/* M3a/M3b synthetic stream producer: single POST, refused connect, and
 * shared-fd / reuse / cross-process / ABA scenarios. */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <unistd.h>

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

static int build_post(char *req, size_t cap, const char *body,
                      size_t *total_out, size_t *blen_out)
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
    *total_out = (size_t)rlen;
    *blen_out = blen;
    return 0;
}

static size_t read_response(int fd, int *status_out)
{
    char resp[512];
    size_t got = 0;
    ssize_t n;
    struct timeval tv = {.tv_sec = 5, .tv_usec = 0};

    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    while ((n = recv(fd, resp + got, sizeof(resp) - 1 - got, 0)) > 0) {
        got += (size_t)n;
        if (got >= sizeof(resp) - 1)
            break;
    }
    resp[got] = 0;
    int status = 0;
    if (strncmp(resp, "HTTP/1.1 ", 9) == 0)
        status = atoi(resp + 9);
    *status_out = status;
    return got;
}

static int mode_single(int port, const char *body)
{
    char req[4096];
    size_t blen, total;
    int fd, status;
    ssize_t sent;
    size_t got;

    if (build_post(req, sizeof(req), body, &total, &blen) != 0) {
        printf("{\"mode\":\"single\",\"ok\":false,\"error\":\"request_too_large\"}\n");
        return 1;
    }
    fd = connect_loopback(port);
    if (fd < 0) {
        printf("{\"mode\":\"single\",\"ok\":false,\"errno\":%d,"
               "\"port\":%d,\"bytes\":%zu,\"path\":\"/l3\"}\n",
               errno, port, total);
        return 1;
    }
    sent = send(fd, req, total, MSG_NOSIGNAL);
    if (sent != (ssize_t)total) {
        int e = sent < 0 ? errno : 0;
        close(fd);
        printf("{\"mode\":\"single\",\"ok\":false,\"errno\":%d,"
               "\"port\":%d,\"bytes\":%zu,\"path\":\"/l3\","
               "\"error\":\"single_send_incomplete\"}\n",
               e, port, total);
        return 1;
    }
    got = read_response(fd, &status);
    close(fd);
    printf("{\"mode\":\"single\",\"ok\":%s,\"bytes\":%zu,"
           "\"path\":\"/l3\",\"method\":\"POST\",\"port\":%d,"
           "\"body_len\":%zu,\"response_bytes\":%zu,\"status\":%d}\n",
           (got > 0 && status == 200) ? "true" : "false", total, port, blen,
           got, status);
    fflush(stdout);
    return (got > 0 && status == 200) ? 0 : 1;
}

static int mode_refused(int port)
{
    int fd = connect_loopback(port);
    int e = errno;

    if (fd >= 0) {
        close(fd);
        printf("{\"mode\":\"refused\",\"ok\":false,\"port\":%d,"
               "\"errno\":0}\n", port);
        return 1;
    }
    int ok = (e == ECONNREFUSED);
    printf("{\"mode\":\"refused\",\"ok\":%s,\"port\":%d,\"errno\":%d}\n",
           ok ? "true" : "false", port, e);
    fflush(stdout);
    return ok ? 0 : 1;
}

static int mode_dup2(int port, const char *body)
{
    char req[4096];
    size_t blen, total, got;
    int fd, fd2, status = 0;
    ssize_t sent;

    if (build_post(req, sizeof(req), body, &total, &blen) != 0) {
        printf("{\"mode\":\"dup2\",\"ok\":false,\"error\":\"request_too_large\"}\n");
        return 1;
    }
    fd = connect_loopback(port);
    if (fd < 0) {
        printf("{\"mode\":\"dup2\",\"ok\":false,\"errno\":%d,\"port\":%d,"
               "\"bytes\":%zu}\n", errno, port, total);
        return 1;
    }
    fd2 = fcntl(fd, F_DUPFD, 0);
    if (fd2 < 0 || fd2 == fd) {
        int e = errno;
        if (fd2 >= 0)
            close(fd2);
        close(fd);
        printf("{\"mode\":\"dup2\",\"ok\":false,\"errno\":%d,\"port\":%d,"
               "\"error\":\"dup_failed\"}\n", e, port);
        return 1;
    }
    sent = send(fd2, req, total, MSG_NOSIGNAL);
    if (sent != (ssize_t)total) {
        int e = sent < 0 ? errno : 0;
        close(fd2);
        close(fd);
        printf("{\"mode\":\"dup2\",\"ok\":false,\"errno\":%d,\"port\":%d,"
               "\"fd\":%d,\"dup_fd\":%d,\"error\":\"dup_send_incomplete\"}\n",
               e, port, fd, fd2);
        return 1;
    }
    got = read_response(fd2, &status);
    close(fd2);
    close(fd);
    int ok = (got > 0 && status == 200);
    printf("{\"mode\":\"dup2\",\"ok\":%s,\"fd\":%d,\"dup_fd\":%d,"
           "\"same_ofd\":%s,\"bytes\":%zu,\"path\":\"/l3\",\"method\":\"POST\","
           "\"port\":%d,\"body_len\":%zu,\"response_bytes\":%zu,\"status\":%d}\n",
           ok ? "true" : "false", fd, fd2, (fd2 != fd) ? "true" : "false",
           total, port, blen, got, status);
    fflush(stdout);
    return ok ? 0 : 1;
}

static int mode_repeat(const char *mode, int port, const char *body, int count)
{
    char req[4096];
    size_t blen, total;
    int *fds;
    int ok_count = 0, first_fd = -1, same_fd = 1, err = 0;
    int i;
    char err_name[64] = "";

    if (build_post(req, sizeof(req), body, &total, &blen) != 0) {
        printf("{\"mode\":\"%s\",\"ok\":false,\"error\":\"request_too_large\"}\n",
               mode);
        return 1;
    }
    fds = calloc((size_t)count, sizeof(int));
    if (!fds) {
        printf("{\"mode\":\"%s\",\"ok\":false,\"error\":\"oom\"}\n", mode);
        return 1;
    }
    for (i = 0; i < count; i++) {
        int fd = connect_loopback(port);
        if (fd < 0) {
            err = errno;
            snprintf(err_name, sizeof(err_name), "connect_failed");
            break;
        }
        fds[i] = fd;
        if (i == 0)
            first_fd = fd;
        else if (fd != first_fd)
            same_fd = 0;
        ssize_t sent = send(fd, req, total, MSG_NOSIGNAL);
        if (sent != (ssize_t)total) {
            err = sent < 0 ? errno : 0;
            close(fd);
            snprintf(err_name, sizeof(err_name), "send_incomplete");
            break;
        }
        int status = 0;
        size_t got = read_response(fd, &status);
        close(fd);
        if (got == 0 || status != 200) {
            err = status;
            snprintf(err_name, sizeof(err_name), "bad_response");
            break;
        }
        ok_count++;
    }
    int ok = (ok_count == count);
    printf("{\"mode\":\"%s\",\"ok\":%s,\"count\":%d,\"ok_count\":%d,"
           "\"port\":%d,\"bytes\":%zu,\"total_bytes\":%zu,"
           "\"path\":\"/l3\",\"method\":\"POST\",\"first_fd\":%d,"
           "\"same_fd\":%s,\"fds\":[",
           mode, ok ? "true" : "false", count, ok_count, port, total,
           total * (size_t)ok_count, first_fd, same_fd ? "true" : "false");
    for (i = 0; i < count; i++) {
        if (i < ok_count)
            printf("%s%d", i ? "," : "", fds[i]);
    }
    printf("]");
    if (!ok) {
        printf(",\"errno\":%d,\"error\":\"%s\"", err,
               err_name[0] ? err_name : "iteration_failed");
    }
    printf("}\n");
    fflush(stdout);
    free(fds);
    return ok ? 0 : 1;
}

static int mode_cross_process(int port, const char *body)
{
    char req[4096];
    size_t blen, total;
    int fd, status = 0, wstatus = 0;
    pid_t pid;
    ssize_t sent;

    if (build_post(req, sizeof(req), body, &total, &blen) != 0) {
        printf("{\"mode\":\"cross_process\",\"ok\":false,"
               "\"error\":\"request_too_large\"}\n");
        return 1;
    }
    fd = connect_loopback(port);
    if (fd < 0) {
        printf("{\"mode\":\"cross_process\",\"ok\":false,\"errno\":%d,"
               "\"port\":%d,\"bytes\":%zu}\n", errno, port, total);
        return 1;
    }
    fflush(stdout);
    pid = fork();
    if (pid < 0) {
        int e = errno;
        close(fd);
        printf("{\"mode\":\"cross_process\",\"ok\":false,\"errno\":%d,"
               "\"port\":%d,\"error\":\"fork_failed\"}\n", e, port);
        return 1;
    }
    if (pid == 0) {
        sent = send(fd, req, total, MSG_NOSIGNAL);
        if (sent != (ssize_t)total)
            _exit(1);
        size_t got = read_response(fd, &status);
        close(fd);
        _exit((got > 0 && status == 200) ? 0 : 1);
    }
    while (waitpid(pid, &wstatus, 0) < 0 && errno == EINTR)
        ;
    close(fd);
    int ok = WIFEXITED(wstatus) && WEXITSTATUS(wstatus) == 0;
    printf("{\"mode\":\"cross_process\",\"ok\":%s,\"bytes\":%zu,"
           "\"path\":\"/l3\",\"method\":\"POST\",\"port\":%d,"
           "\"parent_pid\":%d,\"child_pid\":%d,\"parent_fd\":%d,"
           "\"body_len\":%zu}\n",
           ok ? "true" : "false", total, port, (int)getpid(), (int)pid, fd,
           blen);
    fflush(stdout);
    return ok ? 0 : 1;
}

int main(int argc, char **argv)
{
    if (argc < 2) {
        fprintf(stderr,
                "usage: %s single --port P [--body TEXT] | "
                "refused --port P | "
                "dup2 --port P [--body TEXT] | "
                "reuse --port P [--count N] [--body TEXT] | "
                "cross_process --port P [--body TEXT] | "
                "aba --port P [--count N] [--body TEXT]\n",
                argv[0]);
        return 2;
    }
    const char *mode = argv[1];
    int port = -1;
    int count = -1;
    const char *body = "hello-l3";
    for (int i = 2; i < argc; i++) {
        if (strcmp(argv[i], "--port") == 0 && i + 1 < argc)
            port = atoi(argv[++i]);
        else if (strcmp(argv[i], "--body") == 0 && i + 1 < argc)
            body = argv[++i];
        else if (strcmp(argv[i], "--count") == 0 && i + 1 < argc)
            count = atoi(argv[++i]);
        else {
            fprintf(stderr, "unknown argument: %s\n", argv[i]);
            return 2;
        }
    }
    if (port <= 0 || port > 65535) {
        fprintf(stderr, "invalid --port\n");
        return 2;
    }
    if (strcmp(mode, "single") == 0)
        return mode_single(port, body);
    if (strcmp(mode, "refused") == 0)
        return mode_refused(port);
    if (strcmp(mode, "dup2") == 0)
        return mode_dup2(port, body);
    if (strcmp(mode, "cross_process") == 0)
        return mode_cross_process(port, body);
    if (strcmp(mode, "reuse") == 0 || strcmp(mode, "aba") == 0) {
        if (count < 0)
            count = (strcmp(mode, "reuse") == 0) ? 2 : 3;
        if (count < 1 || count > 1024) {
            fprintf(stderr, "invalid --count\n");
            return 2;
        }
        return mode_repeat(mode, port, body, count);
    }
    fprintf(stderr, "unknown mode: %s\n", mode);
    return 2;
}
