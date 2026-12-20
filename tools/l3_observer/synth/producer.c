// SPDX-License-Identifier: GPL-2.0
/* M3a synthetic stream producer: single POST or refused connect. */
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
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

static int mode_single(int port, const char *body)
{
    char req[4096];
    size_t blen = strlen(body);
    int fd, rlen;
    ssize_t n, sent;
    char resp[512];
    size_t total, got = 0;

    rlen = snprintf(req, sizeof(req),
                    "POST /l3 HTTP/1.1\r\n"
                    "Host: 127.0.0.1\r\n"
                    "Content-Type: text/plain\r\n"
                    "Content-Length: %zu\r\n"
                    "Connection: close\r\n\r\n%s",
                    blen, body);
    if (rlen < 0 || (size_t)rlen >= sizeof(req)) {
        printf("{\"mode\":\"single\",\"ok\":false,\"error\":\"request_too_large\"}\n");
        return 1;
    }
    total = (size_t)rlen;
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
    struct timeval tv = {.tv_sec = 5, .tv_usec = 0};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    while ((n = recv(fd, resp + got, sizeof(resp) - 1 - got, 0)) > 0) {
        got += (size_t)n;
        if (got >= sizeof(resp) - 1)
            break;
    }
    close(fd);
    resp[got] = 0;
    int status = 0;
    if (strncmp(resp, "HTTP/1.1 ", 9) == 0)
        status = atoi(resp + 9);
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

int main(int argc, char **argv)
{
    if (argc < 2) {
        fprintf(stderr,
                "usage: %s single --port P [--body TEXT] | "
                "refused --port P\n",
                argv[0]);
        return 2;
    }
    const char *mode = argv[1];
    int port = -1;
    const char *body = "hello-l3";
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
    if (port <= 0 || port > 65535) {
        fprintf(stderr, "invalid --port\n");
        return 2;
    }
    if (strcmp(mode, "single") == 0)
        return mode_single(port, body);
    if (strcmp(mode, "refused") == 0)
        return mode_refused(port);
    fprintf(stderr, "unknown mode: %s\n", mode);
    return 2;
}
