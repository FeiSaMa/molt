// SPDX-License-Identifier: GPL-2.0
/*
 * M3a socket collector: loads socket.bpf.o, attaches all programs, consumes
 * the ring buffer into <out>/socket_events.jsonl and writes
 * <out>/socket_seal.json.  Never escalates privileges.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include <bpf/bpf.h>
#include <bpf/libbpf.h>

#include "l3_socket_event.h"

#define PATH_MAX_LOCAL 4096

struct sha256 {
    uint32_t h[8];
    uint64_t bits;
    uint8_t buf[64];
    size_t len;
};

static uint32_t ror32(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }

static void sha256_block(struct sha256 *s, const uint8_t *p)
{
    static const uint32_t k[64] = {
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b,
        0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01,
        0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7,
        0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc,
        0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152,
        0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
        0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
        0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819,
        0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08,
        0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f,
        0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
        0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
    uint32_t w[64], a, b, c, d, e, f, g, h;

    for (int i = 0; i < 16; i++)
        w[i] = ((uint32_t)p[4 * i] << 24) | ((uint32_t)p[4 * i + 1] << 16) |
               ((uint32_t)p[4 * i + 2] << 8) | p[4 * i + 3];
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = ror32(w[i - 15], 7) ^ ror32(w[i - 15], 18) ^
                      (w[i - 15] >> 3);
        uint32_t s1 = ror32(w[i - 2], 17) ^ ror32(w[i - 2], 19) ^
                      (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    a = s->h[0]; b = s->h[1]; c = s->h[2]; d = s->h[3];
    e = s->h[4]; f = s->h[5]; g = s->h[6]; h = s->h[7];
    for (int i = 0; i < 64; i++) {
        uint32_t S1 = ror32(e, 6) ^ ror32(e, 11) ^ ror32(e, 25);
        uint32_t ch = (e & f) ^ ((~e) & g);
        uint32_t t1 = h + S1 + ch + k[i] + w[i];
        uint32_t S0 = ror32(a, 2) ^ ror32(a, 13) ^ ror32(a, 22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = S0 + maj;
        h = g; g = f; f = e; e = d + t1;
        d = c; c = b; b = a; a = t1 + t2;
    }
    s->h[0] += a; s->h[1] += b; s->h[2] += c; s->h[3] += d;
    s->h[4] += e; s->h[5] += f; s->h[6] += g; s->h[7] += h;
}

static void sha256_init(struct sha256 *s)
{
    static const uint32_t iv[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372,
                                   0xa54ff53a, 0x510e527f, 0x9b05688c,
                                   0x1f83d9ab, 0x5be0cd19};
    memcpy(s->h, iv, sizeof(iv));
    s->bits = 0;
    s->len = 0;
}

static void sha256_update(struct sha256 *s, const void *data, size_t n)
{
    const uint8_t *p = data;

    s->bits += (uint64_t)n * 8;
    while (n > 0) {
        size_t take = 64 - s->len;
        if (take > n)
            take = n;
        memcpy(s->buf + s->len, p, take);
        s->len += take;
        p += take;
        n -= take;
        if (s->len == 64) {
            sha256_block(s, s->buf);
            s->len = 0;
        }
    }
}

static void sha256_final(struct sha256 *s, uint8_t out[32])
{
    uint64_t bits = s->bits;
    uint8_t pad = 0x80;

    sha256_update(s, &pad, 1);
    uint8_t zero = 0;
    while (s->len != 56)
        sha256_update(s, &zero, 1);
    uint8_t lenb[8];
    for (int i = 0; i < 8; i++)
        lenb[i] = (uint8_t)(bits >> (56 - 8 * i));
    sha256_update(s, lenb, 8);
    for (int i = 0; i < 8; i++) {
        out[4 * i] = (uint8_t)(s->h[i] >> 24);
        out[4 * i + 1] = (uint8_t)(s->h[i] >> 16);
        out[4 * i + 2] = (uint8_t)(s->h[i] >> 8);
        out[4 * i + 3] = (uint8_t)s->h[i];
    }
}

static void sha256_hex(const uint8_t d[32], char hex[65])
{
    static const char *x = "0123456789abcdef";
    for (int i = 0; i < 32; i++) {
        hex[2 * i] = x[d[i] >> 4];
        hex[2 * i + 1] = x[d[i] & 15];
    }
    hex[64] = 0;
}

struct collector {
    FILE *events;
    struct sha256 sha;
    uint64_t bytes_written;
    uint64_t lines;
    uint64_t records_seen;
    uint64_t bad_records;
    int io_error;
};

static volatile sig_atomic_t g_stop;
static volatile sig_atomic_t g_signal;

static void on_signal(int sig)
{
    g_signal = sig;
    g_stop = 1;
}

static void json_string(FILE *f, const uint8_t *s, size_t max)
{
    size_t n = 0;
    int first = 1;

    fputc('"', f);
    while (n < max && s[n] != 0)
        n++;
    for (size_t i = 0; i < n; i++) {
        uint8_t c = s[i];
        if (c >= 0x20 && c < 0x7f && c != '"' && c != '\\') {
            fputc(c, f);
        } else {
            fprintf(f, "\\u%04x", c);
        }
        first = 0;
    }
    (void)first;
    fputc('"', f);
}

static const char *kind_name(uint32_t kind)
{
    switch (kind) {
    case L3_SK_CONNECT:
        return "connect";
    case L3_SK_SUBMIT:
        return "submit";
    default:
        return NULL;
    }
}

static int emit_event(struct collector *col,
                      const struct l3_socket_raw_event *ev)
{
    const char *kind = kind_name(ev->kind);
    char ip[INET6_ADDRSTRLEN] = "0.0.0.0";
    char *buf = NULL;
    size_t len = 0;
    FILE *m;

    if (!kind) {
        col->bad_records++;
        return 0;
    }
    if (ev->peer_family == 2)
        inet_ntop(AF_INET, ev->peer_addr, ip, sizeof(ip));
    else if (ev->peer_family == 10)
        inet_ntop(AF_INET6, ev->peer_addr, ip, sizeof(ip));
    m = open_memstream(&buf, &len);
    if (!m) {
        col->io_error = 1;
        return -1;
    }
    fprintf(m,
            "{\"schema\":%d,\"kind\":\"%s\",\"cpu\":%u,\"seq\":%llu,"
            "\"ktime_ns\":%llu,\"pid\":%u,\"tgid\":%u,\"comm\":",
            L3_SOCKET_SCHEMA, kind, ev->cpu, (unsigned long long)ev->seq,
            (unsigned long long)ev->ktime_ns, ev->pid, ev->tgid);
    json_string(m, ev->comm, sizeof(ev->comm));
    fprintf(m,
            ",\"sock\":%llu,\"file\":%llu,\"sk\":%llu,"
            "\"sk_cookie\":%llu,\"len\":%llu,\"ret\":%lld,"
            "\"family\":%u,\"type\":%u,\"peer_family\":%u,"
            "\"peer_port\":%u,\"peer_addr\":\"%s\","
            "\"local_port\":%u,\"remote_port\":%u,"
            "\"sockaddr_len\":%u,\"read_error_bits\":%u}\n",
            (unsigned long long)ev->sock, (unsigned long long)ev->file,
            (unsigned long long)ev->sk, (unsigned long long)ev->sk_cookie,
            (unsigned long long)ev->len, (long long)ev->ret, ev->family,
            ev->type, ev->peer_family, ev->peer_port, ip, ev->local_port,
            ev->remote_port, ev->sockaddr_len, ev->err_bits);
    if (ferror(m) || fflush(m) != 0) {
        fclose(m);
        free(buf);
        col->io_error = 1;
        return -1;
    }
    if (fclose(m) != 0) {
        free(buf);
        col->io_error = 1;
        return -1;
    }
    if (fwrite(buf, 1, len, col->events) != len ||
        fflush(col->events) != 0) {
        free(buf);
        col->io_error = 1;
        return -1;
    }
    sha256_update(&col->sha, buf, len);
    col->bytes_written += len;
    col->lines++;
    free(buf);
    return 0;
}

static int handle_event(void *ctx, void *data, size_t size)
{
    struct collector *col = ctx;

    col->records_seen++;
    if (size != sizeof(struct l3_socket_raw_event)) {
        col->bad_records++;
        return 0;
    }
    return emit_event(col, data);
}

static int snapshot_stats(int map_fd, int ncpus,
                          struct l3_socket_cpu_stats *per_cpu)
{
    size_t stride = (sizeof(struct l3_socket_cpu_stats) + 7) & ~(size_t)7;
    uint8_t *buf = calloc((size_t)ncpus, stride);
    __u32 zero = 0;
    int ret;

    if (!buf)
        return -1;
    ret = bpf_map_lookup_elem(map_fd, &zero, buf);
    if (ret == 0) {
        for (int i = 0; i < ncpus; i++)
            memcpy(&per_cpu[i], buf + (size_t)i * stride,
                   sizeof(struct l3_socket_cpu_stats));
    }
    free(buf);
    return ret;
}

static void sum_stats(const struct l3_socket_cpu_stats *per_cpu, int ncpus,
                      struct l3_socket_cpu_stats *out)
{
    memset(out, 0, sizeof(*out));
    for (int i = 0; i < ncpus; i++) {
        out->eligible += per_cpu[i].eligible;
        out->submitted += per_cpu[i].submitted;
        out->reserve_fail += per_cpu[i].reserve_fail;
        out->read_err += per_cpu[i].read_err;
        out->map_err += per_cpu[i].map_err;
        out->discard += per_cpu[i].discard;
    }
}

static uint64_t now_ns(void)
{
    struct timespec ts;

    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void usage(const char *argv0)
{
    fprintf(stderr,
            "usage: %s --object FILE --out DIR --duration-ms N "
            "[--ready-file PATH]\n",
            argv0);
}

int main(int argc, char **argv)
{
    static const struct option opts[] = {
        {"object", required_argument, NULL, 'o'},
        {"out", required_argument, NULL, 'd'},
        {"duration-ms", required_argument, NULL, 't'},
        {"ready-file", required_argument, NULL, 'r'},
        {"help", no_argument, NULL, 'h'},
        {NULL, 0, NULL, 0},
    };
    const char *object = NULL, *outdir = NULL, *ready_file = NULL;
    int duration_ms = 0, opt;
    char events_path[PATH_MAX_LOCAL], seal_path[PATH_MAX_LOCAL];
    char seal_tmp[PATH_MAX_LOCAL];
    struct collector col;
    struct bpf_object *obj = NULL;
    struct bpf_link **links = NULL;
    int nlinks = 0, link_cap = 0;
    struct ring_buffer *rb = NULL;
    int events_fd = -1, stats_fd = -1, config_fd = -1;
    int ncpus = 0;
    struct l3_socket_cpu_stats *per_cpu = NULL;
    struct l3_socket_cpu_stats totals, final_totals;
    struct l3_socket_config cfg = {0};
    char sha_hex[65];
    uint8_t digest[32];
    const char *stop_reason = "error";
    int complete = 0, stats_ok = 0, stable = 0, rc = 1;
    uint64_t deadline;
    struct bpf_program *prog;

    memset(&col, 0, sizeof(col));
    while ((opt = getopt_long(argc, argv, "o:d:t:r:h", opts, NULL)) != -1) {
        switch (opt) {
        case 'o': object = optarg; break;
        case 'd': outdir = optarg; break;
        case 't': duration_ms = atoi(optarg); break;
        case 'r': ready_file = optarg; break;
        case 'h': usage(argv[0]); return 0;
        default: usage(argv[0]); return 2;
        }
    }
    if (!object || !outdir || duration_ms <= 0 || optind != argc) {
        usage(argv[0]);
        return 2;
    }
    umask(077);
    if (mkdir(outdir, 0700) != 0 && errno != EEXIST) {
        fprintf(stderr, "mkdir %s: %s\n", outdir, strerror(errno));
        return 1;
    }
    if (snprintf(events_path, sizeof(events_path), "%s/socket_events.jsonl",
                 outdir) >= (int)sizeof(events_path) ||
        snprintf(seal_path, sizeof(seal_path), "%s/socket_seal.json",
                 outdir) >= (int)sizeof(seal_path) ||
        snprintf(seal_tmp, sizeof(seal_tmp), "%s/socket_seal.json.tmp",
                 outdir) >= (int)sizeof(seal_tmp)) {
        fprintf(stderr, "path too long\n");
        return 1;
    }

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGPIPE, SIG_IGN);

    col.events = fopen(events_path, "wb");
    if (!col.events) {
        fprintf(stderr, "open %s: %s\n", events_path, strerror(errno));
        goto out;
    }
    sha256_init(&col.sha);

    obj = bpf_object__open_file(object, NULL);
    if (!obj || libbpf_get_error(obj)) {
        fprintf(stderr, "open bpf object %s failed\n", object);
        obj = NULL;
        goto out;
    }
    if (bpf_object__load(obj) != 0) {
        fprintf(stderr, "load bpf object failed\n");
        goto out;
    }
    bpf_object__for_each_program(prog, obj) {
        struct bpf_link *link;

        if (nlinks == link_cap) {
            int ncap = link_cap ? link_cap * 2 : 8;
            struct bpf_link **nl = realloc(links, (size_t)ncap * sizeof(*nl));
            if (!nl)
                goto out;
            links = nl;
            link_cap = ncap;
        }
        link = bpf_program__attach(prog);
        if (!link || libbpf_get_error(link)) {
            fprintf(stderr, "attach %s failed\n", bpf_program__name(prog));
            goto out;
        }
        links[nlinks++] = link;
    }
    {
        struct bpf_map *events_map = bpf_object__find_map_by_name(obj, "events");
        struct bpf_map *stats_map = bpf_object__find_map_by_name(obj, "stats");
        struct bpf_map *config_map =
            bpf_object__find_map_by_name(obj, "l3_config");
        if (!events_map || !stats_map || !config_map) {
            fprintf(stderr, "missing required maps\n");
            goto out;
        }
        events_fd = bpf_map__fd(events_map);
        stats_fd = bpf_map__fd(stats_map);
        config_fd = bpf_map__fd(config_map);
    }
    ncpus = libbpf_num_possible_cpus();
    if (ncpus <= 0) {
        fprintf(stderr, "possible cpus\n");
        goto out;
    }
    per_cpu = calloc((size_t)ncpus, sizeof(*per_cpu));
    if (!per_cpu)
        goto out;
    rb = ring_buffer__new(events_fd, handle_event, &col, NULL);
    if (!rb) {
        fprintf(stderr, "ring_buffer__new failed\n");
        goto out;
    }
    cfg.armed = 1;
    {
        __u32 zero = 0;
        if (bpf_map_update_elem(config_fd, &zero, &cfg, BPF_ANY) != 0) {
            fprintf(stderr, "arm config failed\n");
            goto out;
        }
    }
    if (ready_file) {
        FILE *rf = fopen(ready_file, "w");
        if (!rf) {
            fprintf(stderr, "ready file %s: %s\n", ready_file,
                    strerror(errno));
            goto out;
        }
        fputs("ready\n", rf);
        fclose(rf);
    }
    deadline = now_ns() + (uint64_t)duration_ms * 1000000ull;
    stop_reason = "duration";
    while (!g_stop && now_ns() < deadline) {
        int pr = ring_buffer__poll(rb, 50);
        if (pr < 0 && pr != -EINTR) {
            col.io_error = 1;
            stop_reason = "error";
            break;
        }
        struct pollfd pfd = {.fd = STDIN_FILENO, .events = POLLIN};
        if (poll(&pfd, 1, 0) > 0 && (pfd.revents & POLLIN)) {
            char b;
            if (read(STDIN_FILENO, &b, 1) > 0 || (pfd.revents & POLLHUP)) {
                stop_reason = "stdin";
                break;
            }
        }
    }
    if (g_stop) {
        if (g_signal == SIGINT)
            stop_reason = "signal_int";
        else if (g_signal == SIGTERM)
            stop_reason = "signal_term";
    }
    cfg.armed = 0;
    {
        __u32 zero = 0;
        (void)bpf_map_update_elem(config_fd, &zero, &cfg, BPF_ANY);
    }
    {
        int stable_rounds = 0;
        struct l3_socket_cpu_stats prev;
        uint64_t prev_seen = (uint64_t)-1;

        memset(&prev, 0, sizeof(prev));
        for (int i = 0; i < 200; i++) {
            if (ring_buffer__consume(rb) < 0) {
                col.io_error = 1;
                break;
            }
            if (snapshot_stats(stats_fd, ncpus, per_cpu) == 0) {
                sum_stats(per_cpu, ncpus, &totals);
                if (col.records_seen == totals.submitted &&
                    col.records_seen == prev_seen &&
                    memcmp(&prev, &totals, sizeof(prev)) == 0)
                    stable_rounds++;
                else
                    stable_rounds = 0;
                prev = totals;
                prev_seen = col.records_seen;
                if (stable_rounds >= 3) {
                    stable = 1;
                    break;
                }
            }
            usleep(5000);
        }
    }
    if (ring_buffer__consume(rb) < 0)
        col.io_error = 1;
    if (snapshot_stats(stats_fd, ncpus, per_cpu) != 0) {
        fprintf(stderr, "read stats map: %s\n", strerror(errno));
        goto out;
    }
    stats_ok = 1;
    sum_stats(per_cpu, ncpus, &final_totals);
    if (fflush(col.events) != 0 || fsync(fileno(col.events)) != 0)
        col.io_error = 1;
    fclose(col.events);
    col.events = NULL;
    sha256_final(&col.sha, digest);
    sha256_hex(digest, sha_hex);

    {
        uint64_t other = final_totals.read_err + final_totals.map_err +
                         final_totals.discard;
        int lost = final_totals.reserve_fail > 0 || other > 0 ||
                   col.bad_records > 0 ||
                   col.records_seen != final_totals.submitted ||
                   final_totals.eligible !=
                       final_totals.submitted + final_totals.reserve_fail +
                           final_totals.discard ||
                   !stable || col.io_error;
        FILE *sf = fopen(seal_tmp, "w");

        if (!sf) {
            fprintf(stderr, "open %s: %s\n", seal_tmp, strerror(errno));
            goto out;
        }
        complete = !col.io_error && stats_ok;
        fprintf(sf, "{\"schema\":%d,\"complete\":%s,"
                    "\"collector\":\"socket_collector\","
                    "\"stop_reason\":\"%s\",\"cpus\":[",
                L3_SOCKET_SCHEMA, complete ? "true" : "false", stop_reason);
        for (int i = 0; i < ncpus; i++)
            fprintf(sf, "%s%d", i ? "," : "", i);
        fprintf(sf, "],\"counters\":{\"eligible\":%llu,\"submitted\":%llu,"
                    "\"reserve_fail\":%llu,\"read_err\":%llu,"
                    "\"map_err\":%llu,\"discard\":%llu,\"consumed\":%llu,"
                    "\"bad_records\":%llu,\"stable\":%s,\"lost\":%d,"
                    "\"per_cpu\":[",
                (unsigned long long)final_totals.eligible,
                (unsigned long long)final_totals.submitted,
                (unsigned long long)final_totals.reserve_fail,
                (unsigned long long)final_totals.read_err,
                (unsigned long long)final_totals.map_err,
                (unsigned long long)final_totals.discard,
                (unsigned long long)col.records_seen,
                (unsigned long long)col.bad_records, stable ? "true" : "false",
                lost);
        for (int i = 0; i < ncpus; i++)
            fprintf(sf,
                    "%s{\"cpu\":%d,\"eligible\":%llu,\"submitted\":%llu,"
                    "\"reserve_fail\":%llu,\"read_err\":%llu,"
                    "\"map_err\":%llu,\"discard\":%llu}",
                    i ? "," : "", i,
                    (unsigned long long)per_cpu[i].eligible,
                    (unsigned long long)per_cpu[i].submitted,
                    (unsigned long long)per_cpu[i].reserve_fail,
                    (unsigned long long)per_cpu[i].read_err,
                    (unsigned long long)per_cpu[i].map_err,
                    (unsigned long long)per_cpu[i].discard);
        fprintf(sf,
                "]},\"events\":{\"file\":\"socket_events.jsonl\","
                "\"bytes\":%llu,\"sha256\":\"%s\"}}\n",
                (unsigned long long)col.bytes_written, sha_hex);
        if (ferror(sf) || fflush(sf) != 0 || fsync(fileno(sf)) != 0 ||
            fclose(sf) != 0) {
            fprintf(stderr, "write seal failed\n");
            unlink(seal_tmp);
            goto out;
        }
        if (rename(seal_tmp, seal_path) != 0) {
            fprintf(stderr, "rename seal: %s\n", strerror(errno));
            goto out;
        }
    }
    rc = 0;
out:
    if (col.events)
        fclose(col.events);
    if (rb)
        ring_buffer__free(rb);
    for (int i = 0; i < nlinks; i++)
        bpf_link__destroy(links[i]);
    free(links);
    if (obj)
        bpf_object__close(obj);
    free(per_cpu);
    return rc;
}
