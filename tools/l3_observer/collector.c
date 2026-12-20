// SPDX-License-Identifier: GPL-2.0
/*
 * M2 libbpf loader + ringbuf collector prototype.
 *
 * Loads a fixed observer object supplied by the caller, attaches every
 * program, arms the filter/root pid, consumes the unified ringbuf into
 * <out>/events.jsonl, and writes <out>/seal.json.  It never escalates
 * privileges; run under the intended privileged harness.
 */

#define _GNU_SOURCE
#include <linux/types.h>

#include <bpf/bpf.h>
#include <bpf/libbpf.h>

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
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#include "l3_m2_event.h"

#define PATH_MAX_LOCAL 4096

/* ------------------------------ SHA-256 ------------------------------ */

struct sha256_ctx {
    uint32_t state[8];
    uint64_t bitlen;
    uint8_t data[64];
    size_t datalen;
};

static const uint32_t sha256_k[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1,
    0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
    0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
    0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
    0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
    0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
    0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
    0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
    0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
};

static uint32_t ror32(uint32_t x, uint32_t n)
{
    return (x >> n) | (x << (32 - n));
}

static void sha256_transform(struct sha256_ctx *c, const uint8_t data[64])
{
    uint32_t m[64];
    uint32_t a, b, d, e, f, g, h, t1, t2, cc;
    int i, j;

    for (i = 0, j = 0; i < 16; i++, j += 4) {
        m[i] = ((uint32_t)data[j] << 24) | ((uint32_t)data[j + 1] << 16) |
               ((uint32_t)data[j + 2] << 8) | (uint32_t)data[j + 3];
    }
    for (i = 16; i < 64; i++) {
        uint32_t s0 = ror32(m[i - 15], 7) ^ ror32(m[i - 15], 18) ^
                      (m[i - 15] >> 3);
        uint32_t s1 = ror32(m[i - 2], 17) ^ ror32(m[i - 2], 19) ^
                      (m[i - 2] >> 10);
        m[i] = m[i - 16] + s0 + m[i - 7] + s1;
    }
    a = c->state[0];
    b = c->state[1];
    cc = c->state[2];
    d = c->state[3];
    e = c->state[4];
    f = c->state[5];
    g = c->state[6];
    h = c->state[7];
    for (i = 0; i < 64; i++) {
        uint32_t s1 = ror32(e, 6) ^ ror32(e, 11) ^ ror32(e, 25);
        uint32_t ch = (e & f) ^ ((~e) & g);
        uint32_t s0 = ror32(a, 2) ^ ror32(a, 13) ^ ror32(a, 22);
        uint32_t maj = (a & b) ^ (a & cc) ^ (b & cc);
        t1 = h + s1 + ch + sha256_k[i] + m[i];
        t2 = s0 + maj;
        h = g;
        g = f;
        f = e;
        e = d + t1;
        d = cc;
        cc = b;
        b = a;
        a = t1 + t2;
    }
    c->state[0] += a;
    c->state[1] += b;
    c->state[2] += cc;
    c->state[3] += d;
    c->state[4] += e;
    c->state[5] += f;
    c->state[6] += g;
    c->state[7] += h;
}

static void sha256_init(struct sha256_ctx *c)
{
    c->datalen = 0;
    c->bitlen = 0;
    c->state[0] = 0x6a09e667;
    c->state[1] = 0xbb67ae85;
    c->state[2] = 0x3c6ef372;
    c->state[3] = 0xa54ff53a;
    c->state[4] = 0x510e527f;
    c->state[5] = 0x9b05688c;
    c->state[6] = 0x1f83d9ab;
    c->state[7] = 0x5be0cd19;
}

static void sha256_update(struct sha256_ctx *c, const void *data, size_t len)
{
    const uint8_t *p = data;
    size_t i;

    for (i = 0; i < len; i++) {
        c->data[c->datalen++] = p[i];
        if (c->datalen == 64) {
            sha256_transform(c, c->data);
            c->bitlen += 512;
            c->datalen = 0;
        }
    }
}

static void sha256_final(struct sha256_ctx *c, uint8_t out[32])
{
    size_t i = c->datalen;
    uint64_t bits = c->bitlen + (uint64_t)c->datalen * 8;

    if (i < 56) {
        c->data[i++] = 0x80;
        while (i < 56)
            c->data[i++] = 0;
    } else {
        c->data[i++] = 0x80;
        while (i < 64)
            c->data[i++] = 0;
        sha256_transform(c, c->data);
        memset(c->data, 0, 56);
    }
    for (i = 0; i < 8; i++)
        c->data[63 - i] = (uint8_t)(bits >> (i * 8));
    sha256_transform(c, c->data);
    for (i = 0; i < 4; i++) {
        int s = (int)(24 - i * 8);
        out[i] = (uint8_t)(c->state[0] >> s);
        out[4 + i] = (uint8_t)(c->state[1] >> s);
        out[8 + i] = (uint8_t)(c->state[2] >> s);
        out[12 + i] = (uint8_t)(c->state[3] >> s);
        out[16 + i] = (uint8_t)(c->state[4] >> s);
        out[20 + i] = (uint8_t)(c->state[5] >> s);
        out[24 + i] = (uint8_t)(c->state[6] >> s);
        out[28 + i] = (uint8_t)(c->state[7] >> s);
    }
}

static void sha256_hex(const uint8_t digest[32], char hex[65])
{
    static const char *d = "0123456789abcdef";
    int i;

    for (i = 0; i < 32; i++) {
        hex[i * 2] = d[digest[i] >> 4];
        hex[i * 2 + 1] = d[digest[i] & 15];
    }
    hex[64] = 0;
}

/* --------------------------- event JSON writer -------------------------- */

struct collector {
    FILE *events;
    uint64_t lines;
    uint64_t records_seen;
    uint64_t bad_records;
    uint64_t bytes_written;
    int io_error;
    struct sha256_ctx sha;
};

static const char *kind_name(uint32_t kind)
{
    switch (kind) {
    case L3_M2_SYS_ENTER:
        return "sys_enter";
    case L3_M2_SYS_EXIT:
        return "sys_exit";
    case L3_M2_KCLONE_ENTER:
        return "kclone_enter";
    case L3_M2_KCLONE_RETURN:
        return "kclone_return";
    case L3_M2_FORK:
        return "fork";
    case L3_M2_EXEC:
        return "exec";
    case L3_M2_EXIT:
        return "exit";
    default:
        return NULL;
    }
}

static const struct {
    uint32_t bit;
    const char *name;
} err_names[] = {
    {L3_M2_ERR_TASK_ID, "task_id"},
    {L3_M2_ERR_PPID, "ppid"},
    {L3_M2_ERR_COMM, "comm"},
    {L3_M2_ERR_NS_LEVEL, "ns_level"},
    {L3_M2_ERR_FLAGS, "flags"},
    {L3_M2_ERR_EXIT_SIGNAL, "exit_signal"},
    {L3_M2_ERR_CHILD, "child"},
    {L3_M2_ERR_FILENAME, "filename"},
    {L3_M2_ERR_TRACE_ARG, "trace_arg"},
    {L3_M2_ERR_MAP, "map"},
};

static void json_string(FILE *f, const uint8_t *s, size_t max)
{
    size_t i;
    unsigned char c;

    fputc('"', f);
    for (i = 0; i < max; i++) {
        c = s[i];
        if (!c)
            break;
        if (c == '"')
            fputs("\\\"", f);
        else if (c == '\\')
            fputs("\\\\", f);
        else if (c == '\b')
            fputs("\\b", f);
        else if (c == '\f')
            fputs("\\f", f);
        else if (c == '\n')
            fputs("\\n", f);
        else if (c == '\r')
            fputs("\\r", f);
        else if (c == '\t')
            fputs("\\t", f);
        else if (c >= 0x20 && c < 0x7f)
            fputc(c, f);
        else
            fprintf(f, "\\u%04x", c);
    }
    fputc('"', f);
}

static void json_errors(FILE *f, uint32_t bits)
{
    size_t i;
    int first = 1;

    fputc('[', f);
    for (i = 0; i < sizeof(err_names) / sizeof(err_names[0]); i++) {
        if (bits & err_names[i].bit) {
            if (!first)
                fputc(',', f);
            fprintf(f, "\"%s\"", err_names[i].name);
            first = 0;
        }
    }
    fputc(']', f);
}

static int emit_event(struct collector *col, const struct l3_m2_raw_event *ev)
{
    const char *kind = kind_name(ev->kind);
    char *buf = NULL;
    size_t len = 0;
    FILE *m;

    if (!kind) {
        col->bad_records++;
        return 0;
    }
    m = open_memstream(&buf, &len);
    if (!m) {
        col->io_error = 1;
        return -1;
    }
    fprintf(m,
            "{\"schema\":%d,\"kind\":\"%s\",\"cpu\":%u,\"seq\":%llu,"
            "\"ktime_ns\":%llu,\"pid\":%u,\"tgid\":%u,\"ppid\":%u,"
            "\"ns_level\":%u,\"comm\":",
            L3_M2_SCHEMA, kind, ev->cpu, (unsigned long long)ev->seq,
            (unsigned long long)ev->ktime_ns, ev->pid, ev->tgid, ev->ppid,
            ev->ns_level);
    json_string(m, ev->comm, sizeof(ev->comm));
    fprintf(m, ",\"read_error_bits\":%u,\"read_errors\":", ev->err_bits);
    json_errors(m, ev->err_bits);

    switch (ev->kind) {
    case L3_M2_SYS_ENTER:
        fprintf(m, ",\"syscall_nr\":%u,\"arg0\":%llu,\"arg1\":%llu",
                ev->syscall_nr, (unsigned long long)ev->arg0,
                (unsigned long long)ev->arg1);
        break;
    case L3_M2_SYS_EXIT:
        fprintf(m, ",\"syscall_nr\":%u,\"ret\":%lld", ev->syscall_nr,
                (long long)ev->ret);
        break;
    case L3_M2_KCLONE_ENTER:
        fprintf(m, ",\"flags\":%llu,\"exit_signal\":%d",
                (unsigned long long)ev->flags, ev->exit_signal);
        break;
    case L3_M2_KCLONE_RETURN:
        fprintf(m, ",\"ret\":%lld", (long long)ev->ret);
        break;
    case L3_M2_FORK:
        fprintf(m, ",\"parent_pid\":%u,\"parent_tgid\":%u,\"parent_comm\":",
                ev->pid, ev->tgid);
        json_string(m, ev->comm, sizeof(ev->comm));
        fprintf(m, ",\"child_pid\":%u,\"child_tgid\":%u,\"child_comm\":",
                ev->child_pid, ev->child_tgid);
        json_string(m, ev->child_comm, sizeof(ev->child_comm));
        fprintf(m, ",\"child_ns_level\":%u", ev->child_ns_level);
        break;
    case L3_M2_EXEC:
        fprintf(m, ",\"old_pid\":%u,\"filename\":", ev->old_pid);
        json_string(m, ev->filename, sizeof(ev->filename));
        break;
    case L3_M2_EXIT:
        fprintf(m, ",\"group_dead\":%s", ev->group_dead ? "true" : "false");
        break;
    default:
        break;
    }
    fputs("}\n", m);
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

    if (fwrite(buf, 1, len, col->events) != len || fflush(col->events) != 0) {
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
    if (size != sizeof(struct l3_m2_raw_event)) {
        col->bad_records++;
        return 0;
    }
    return emit_event(col, data);
}

/* ----------------------------- map helpers ------------------------------ */

static size_t round_up8(size_t v)
{
    return (v + 7) & ~(size_t)7;
}

static int parse_possible_cpus(int **ids_out, int *count_out)
{
    char buf[512];
    FILE *f = fopen("/sys/devices/system/cpu/possible", "r");
    char *tok, *save = NULL;
    int *ids = NULL;
    int n = 0, cap = 0;

    if (!f)
        return -1;
    if (!fgets(buf, sizeof(buf), f)) {
        fclose(f);
        return -1;
    }
    fclose(f);
    buf[strcspn(buf, "\r\n")] = 0;

    for (tok = strtok_r(buf, ",", &save); tok;
         tok = strtok_r(NULL, ",", &save)) {
        char *dash = strchr(tok, '-');
        long lo, hi, v;

        if (!dash) {
            lo = hi = strtol(tok, NULL, 10);
        } else {
            *dash = 0;
            lo = strtol(tok, NULL, 10);
            hi = strtol(dash + 1, NULL, 10);
        }
        if (lo < 0 || hi < lo || hi > 4095)
            goto err;
        for (v = lo; v <= hi; v++) {
            if (n == cap) {
                int ncap = cap ? cap * 2 : 32;
                int *nids = realloc(ids, (size_t)ncap * sizeof(int));

                if (!nids)
                    goto err;
                ids = nids;
                cap = ncap;
            }
            ids[n++] = (int)v;
        }
    }
    if (n == 0)
        goto err;
    *ids_out = ids;
    *count_out = n;
    return 0;

err:
    free(ids);
    return -1;
}

static int snapshot_stats(const struct bpf_map *map, int ncpus,
                          struct l3_m2_cpu_stats *per_cpu)
{
    size_t stride = round_up8(sizeof(struct l3_m2_cpu_stats));
    size_t total_sz = stride * (size_t)ncpus;
    uint8_t *buf = calloc((size_t)ncpus, stride);
    __u32 zero = 0;
    int i, rc;

    if (!buf)
        return -1;
    rc = bpf_map__lookup_elem(map, &zero, sizeof(zero), buf, total_sz, 0);
    if (rc < 0) {
        free(buf);
        return rc;
    }
    for (i = 0; i < ncpus; i++)
        memcpy(&per_cpu[i], buf + (size_t)i * stride,
               sizeof(struct l3_m2_cpu_stats));
    free(buf);
    return 0;
}

static void sum_stats(const struct l3_m2_cpu_stats *per, int n,
                      struct l3_m2_cpu_stats *out)
{
    int i;

    memset(out, 0, sizeof(*out));
    for (i = 0; i < n; i++) {
        out->eligible += per[i].eligible;
        out->submitted += per[i].submitted;
        out->reserve_fail += per[i].reserve_fail;
        out->read_err += per[i].read_err;
        out->map_err += per[i].map_err;
        out->discard += per[i].discard;
    }
}

static uint64_t now_ms(void)
{
    struct timespec ts;

    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000 + (uint64_t)ts.tv_nsec / 1000000;
}

static volatile sig_atomic_t g_signal;
static volatile sig_atomic_t g_stop;

static void on_signal(int sig)
{
    g_signal = sig;
    g_stop = 1;
}

static void usage(const char *argv0)
{
    fprintf(stderr,
            "usage: %s --object FILE --out DIR --duration-ms N "
            "[--root-pid PID] [--ready-file PATH]\n",
            argv0);
}

int main(int argc, char **argv)
{
    static const struct option opts[] = {
        {"object", required_argument, NULL, 'o'},
        {"out", required_argument, NULL, 'd'},
        {"duration-ms", required_argument, NULL, 't'},
        {"root-pid", required_argument, NULL, 'p'},
        {"ready-file", required_argument, NULL, 'r'},
        {"help", no_argument, NULL, 'h'},
        {NULL, 0, NULL, 0},
    };
    const char *object = NULL;
    const char *outdir = NULL;
    const char *ready_file = NULL;
    int duration_ms = 0;
    int root_pid = 0;
    int opt;
    char events_path[PATH_MAX_LOCAL];
    char seal_path[PATH_MAX_LOCAL];
    char seal_tmp[PATH_MAX_LOCAL];
    struct collector col;
    struct bpf_object *obj = NULL;
    struct bpf_link **links = NULL;
    int nlinks = 0, link_cap = 0;
    struct ring_buffer *rb = NULL;
    const struct bpf_map *events_map, *stats_map, *config_map, *tracked_map;
    struct bpf_program *prog;
    int ncpus = 0;
    int *cpu_ids = NULL;
    struct l3_m2_cpu_stats *per_cpu = NULL;
    struct l3_m2_cpu_stats totals, final_totals;
    char sha_hex[65];
    uint8_t digest[32];
    const char *stop_reason = "error";
    int complete = 0;
    int rc = 1;
    int stats_ok = 0;
    int stable = 0;
    struct l3_m2_config cfg;
    uint64_t loop_start;
    uint64_t duration;
    int watch_stdin = 1;

    memset(&col, 0, sizeof(col));
    while ((opt = getopt_long(argc, argv, "o:d:t:p:r:h", opts, NULL)) != -1) {
        switch (opt) {
        case 'o':
            object = optarg;
            break;
        case 'd':
            outdir = optarg;
            break;
        case 't':
            duration_ms = atoi(optarg);
            break;
        case 'p':
            root_pid = atoi(optarg);
            break;
        case 'r':
            ready_file = optarg;
            break;
        case 'h':
            usage(argv[0]);
            return 0;
        default:
            usage(argv[0]);
            return 2;
        }
    }
    if (!object || !outdir || duration_ms <= 0 || optind != argc) {
        usage(argv[0]);
        return 2;
    }
    if (root_pid < 0) {
        fprintf(stderr, "invalid --root-pid\n");
        return 2;
    }
    umask(077);
    if (mkdir(outdir, 0700) != 0 && errno != EEXIST) {
        fprintf(stderr, "mkdir %s: %s\n", outdir, strerror(errno));
        return 1;
    }
    if (snprintf(events_path, sizeof(events_path), "%s/events.jsonl", outdir) >=
            (int)sizeof(events_path) ||
        snprintf(seal_path, sizeof(seal_path), "%s/seal.json", outdir) >=
            (int)sizeof(seal_path) ||
        snprintf(seal_tmp, sizeof(seal_tmp), "%s/seal.json.tmp", outdir) >=
            (int)sizeof(seal_tmp)) {
        fprintf(stderr, "path too long\n");
        return 1;
    }

    {
        struct sigaction sa;
        memset(&sa, 0, sizeof(sa));
        sa.sa_handler = on_signal;
        sigemptyset(&sa.sa_mask);
        sigaction(SIGINT, &sa, NULL);
        sigaction(SIGTERM, &sa, NULL);
    }

    col.events = fopen(events_path, "wb");
    if (!col.events) {
        fprintf(stderr, "open %s: %s\n", events_path, strerror(errno));
        return 1;
    }
    sha256_init(&col.sha);

    obj = bpf_object__open_file(object, NULL);
    if (!obj) {
        fprintf(stderr, "open bpf object %s: %s\n", object, strerror(errno));
        goto out;
    }
    if (bpf_object__load(obj) != 0) {
        fprintf(stderr, "load bpf object: %s\n", strerror(errno));
        goto out;
    }
    events_map = bpf_object__find_map_by_name(obj, "events");
    stats_map = bpf_object__find_map_by_name(obj, "stats");
    config_map = bpf_object__find_map_by_name(obj, "l3_config");
    tracked_map = bpf_object__find_map_by_name(obj, "tracked");
    if (!events_map || !stats_map || !config_map || !tracked_map) {
        fprintf(stderr, "missing required map\n");
        goto out;
    }
    rb = ring_buffer__new(bpf_map__fd(events_map), handle_event, &col, NULL);
    if (!rb) {
        fprintf(stderr, "ring_buffer__new: %s\n", strerror(errno));
        goto out;
    }
    ncpus = libbpf_num_possible_cpus();
    if (ncpus <= 0) {
        fprintf(stderr, "cannot determine possible CPUs\n");
        goto out;
    }
    {
        int parsed = 0;
        int *ids = NULL;

        if (parse_possible_cpus(&ids, &parsed) != 0) {
            fprintf(stderr, "cannot parse possible CPUs\n");
            goto out;
        }
        if (parsed != ncpus) {
            fprintf(stderr, "possible CPU mismatch (%d vs %d)\n", parsed,
                    ncpus);
            free(ids);
            goto out;
        }
        cpu_ids = ids;
        ncpus = parsed;
    }
    per_cpu = calloc((size_t)ncpus, sizeof(*per_cpu));
    if (!per_cpu) {
        fprintf(stderr, "calloc stats\n");
        goto out;
    }

    bpf_object__for_each_program(prog, obj) {
        struct bpf_link *link;
        const char *name = bpf_program__name(prog);

        if (nlinks == link_cap) {
            int ncap = link_cap ? link_cap * 2 : 16;
            struct bpf_link **nl =
                realloc(links, (size_t)ncap * sizeof(*links));

            if (!nl) {
                fprintf(stderr, "realloc links\n");
                goto out;
            }
            links = nl;
            link_cap = ncap;
        }
        link = bpf_program__attach(prog);
        if (!link) {
            fprintf(stderr, "attach %s: %s\n", name ? name : "?...",
                    strerror(errno));
            goto out;
        }
        links[nlinks++] = link;
    }
    if (nlinks == 0) {
        fprintf(stderr, "object has no programs\n");
        goto out;
    }

    if (root_pid > 0) {
        __u32 k = (__u32)root_pid;
        __u32 one = 1;

        if (bpf_map_update_elem(bpf_map__fd(tracked_map), &k, &one, BPF_ANY) !=
            0) {
            fprintf(stderr, "tracked root pid: %s\n", strerror(errno));
            goto out;
        }
    }
    cfg.armed = 1;
    cfg.filter_tree = root_pid > 0 ? 1 : 0;
    {
        __u32 zero = 0;

        if (bpf_map_update_elem(bpf_map__fd(config_map), &zero, &cfg,
                                BPF_ANY) != 0) {
            fprintf(stderr, "arm config: %s\n", strerror(errno));
            goto out;
        }
    }
    if (ready_file) {
        int fd = open(ready_file, O_WRONLY | O_CREAT | O_TRUNC, 0600);

        if (fd < 0) {
            fprintf(stderr, "ready file %s: %s\n", ready_file, strerror(errno));
            goto out;
        }
        close(fd);
    }

    duration = (uint64_t)duration_ms;
    loop_start = now_ms();
    while (!g_stop) {
        struct pollfd fds[2];
        int nfds = 0;
        int timeout_ms;
        uint64_t elapsed = now_ms() - loop_start;
        int pr;

        if (g_signal == SIGINT) {
            stop_reason = "signal_int";
            break;
        }
        if (g_signal == SIGTERM) {
            stop_reason = "signal_term";
            break;
        }
        if (elapsed >= duration) {
            stop_reason = "deadline";
            break;
        }
        timeout_ms = (int)(duration - elapsed);
        if (timeout_ms > 100)
            timeout_ms = 100;
        if (timeout_ms < 0)
            timeout_ms = 0;

        fds[nfds].fd = ring_buffer__epoll_fd(rb);
        fds[nfds].events = POLLIN;
        fds[nfds].revents = 0;
        nfds++;
        if (watch_stdin) {
            fds[nfds].fd = STDIN_FILENO;
            fds[nfds].events = POLLIN;
            fds[nfds].revents = 0;
            nfds++;
        }
        pr = poll(fds, (nfds_t)nfds, timeout_ms);
        if (pr > 0) {
            if (fds[0].revents & POLLIN) {
                if (ring_buffer__consume(rb) < 0) {
                    col.io_error = 1;
                    stop_reason = "error";
                    break;
                }
            }
            if (nfds == 2 &&
                (fds[1].revents & (POLLIN | POLLHUP | POLLERR))) {
                char ch;
                ssize_t nr = read(STDIN_FILENO, &ch, 1);

                if (nr > 0) {
                    stop_reason = "stdin";
                    break;
                }
                if (nr == 0 ||
                    (nr < 0 && errno != EINTR && errno != EAGAIN))
                    watch_stdin = 0;
            }
        } else if (pr < 0 && errno != EINTR) {
            col.io_error = 1;
            stop_reason = "error";
            break;
        }
        if (ring_buffer__consume(rb) < 0) {
            col.io_error = 1;
            stop_reason = "error";
            break;
        }
    }
    if (g_stop && g_signal == SIGINT)
        stop_reason = "signal_int";
    else if (g_stop && g_signal == SIGTERM)
        stop_reason = "signal_term";

    /* Disarm before taking the final counter snapshot. */
    {
        __u32 zero = 0;
        struct l3_m2_config off = {.armed = 0, .filter_tree = cfg.filter_tree};

        (void)bpf_map_update_elem(bpf_map__fd(config_map), &zero, &off, BPF_ANY);
    }

    /* Drain to a stable watermark. */
    {
        int stable_rounds = 0;
        struct l3_m2_cpu_stats prev;
        uint64_t prev_seen = (uint64_t)-1;
        int i;

        memset(&prev, 0, sizeof(prev));
        for (i = 0; i < 200; i++) {
            if (ring_buffer__consume(rb) < 0) {
                col.io_error = 1;
                break;
            }
            if (snapshot_stats(stats_map, ncpus, per_cpu) == 0) {
                sum_stats(per_cpu, ncpus, &totals);
                if (col.records_seen == totals.submitted &&
                    col.records_seen == prev_seen &&
                    memcmp(&prev, &totals, sizeof(prev)) == 0) {
                    stable_rounds++;
                } else {
                    stable_rounds = 0;
                }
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

    if (snapshot_stats(stats_map, ncpus, per_cpu) != 0) {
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
        uint64_t other_errors = final_totals.read_err + final_totals.map_err +
                                final_totals.discard;
        int lost = final_totals.reserve_fail > 0 || other_errors > 0 ||
                   col.bad_records > 0 ||
                   col.records_seen != final_totals.submitted ||
                   final_totals.eligible !=
                       final_totals.submitted + final_totals.reserve_fail +
                           final_totals.discard ||
                   !stable || col.io_error;
        FILE *sf = fopen(seal_tmp, "w");
        int i, fd;

        complete = !col.io_error && stats_ok;
        if (!sf) {
            fprintf(stderr, "open %s: %s\n", seal_tmp, strerror(errno));
            goto out;
        }
        fprintf(sf, "{\n");
        fprintf(sf, " \"schema\":%d,\n", L3_M2_SCHEMA);
        fprintf(sf, " \"complete\":%s,\n", complete ? "true" : "false");
        fprintf(sf,
                " \"collector\":{\"pid\":%d,\"stop_reason\":\"%s\","
                "\"exit_code\":%d},\n",
                (int)getpid(), stop_reason, complete ? 0 : 1);
        if (root_pid > 0)
            fprintf(sf, " \"filter\":{\"mode\":\"tree\",\"root_pid\":%d},\n",
                    root_pid);
        else
            fprintf(sf, " \"filter\":{\"mode\":\"all\",\"root_pid\":null},\n");
        fprintf(sf, " \"possible_cpus\":%d,\n", ncpus);
        fprintf(sf, " \"cpus\":[");
        for (i = 0; i < ncpus; i++)
            fprintf(sf, "%s%d", i ? "," : "", cpu_ids[i]);
        fprintf(sf, "],\n");
        fprintf(sf, " \"counters\":{\n");
        fprintf(sf, "  \"eligible\":%llu,\n",
                (unsigned long long)final_totals.eligible);
        fprintf(sf, "  \"submitted\":%llu,\n",
                (unsigned long long)final_totals.submitted);
        fprintf(sf, "  \"reserve_fail\":%llu,\n",
                (unsigned long long)final_totals.reserve_fail);
        fprintf(sf, "  \"other_errors\":%llu,\n",
                (unsigned long long)other_errors);
        fprintf(sf, "  \"read_err\":%llu,\n",
                (unsigned long long)final_totals.read_err);
        fprintf(sf, "  \"map_err\":%llu,\n",
                (unsigned long long)final_totals.map_err);
        fprintf(sf, "  \"discard\":%llu,\n",
                (unsigned long long)final_totals.discard);
        fprintf(sf, "  \"consumed\":%llu,\n",
                (unsigned long long)col.records_seen);
        fprintf(sf, "  \"bad_records\":%llu,\n",
                (unsigned long long)col.bad_records);
        fprintf(sf, "  \"stable\":%s,\n", stable ? "true" : "false");
        fprintf(sf, "  \"lost\":%s,\n", lost ? "true" : "false");
        fprintf(sf, "  \"per_cpu\":{");
        for (i = 0; i < ncpus; i++) {
            fprintf(sf,
                    "%s\"%d\":{\"eligible\":%llu,\"submitted\":%llu,"
                    "\"reserve_fail\":%llu,\"read_err\":%llu,"
                    "\"map_err\":%llu,\"discard\":%llu}",
                    i ? "," : "", cpu_ids[i],
                    (unsigned long long)per_cpu[i].eligible,
                    (unsigned long long)per_cpu[i].submitted,
                    (unsigned long long)per_cpu[i].reserve_fail,
                    (unsigned long long)per_cpu[i].read_err,
                    (unsigned long long)per_cpu[i].map_err,
                    (unsigned long long)per_cpu[i].discard);
        }
        fprintf(sf, "}\n },\n");
        fprintf(sf,
                " \"events\":{\"file\":\"events.jsonl\",\"bytes\":%llu,"
                "\"lines\":%llu,\"sha256\":\"%s\"}\n",
                (unsigned long long)col.bytes_written,
                (unsigned long long)col.lines, sha_hex);
        fprintf(sf, "}\n");
        if (ferror(sf) || fflush(sf) != 0) {
            fclose(sf);
            fprintf(stderr, "write seal failed\n");
            goto out;
        }
        fd = fileno(sf);
        if (fsync(fd) != 0)
            col.io_error = 1;
        if (fclose(sf) != 0) {
            fprintf(stderr, "close seal failed\n");
            goto out;
        }
        if (rename(seal_tmp, seal_path) != 0) {
            fprintf(stderr, "rename seal: %s\n", strerror(errno));
            goto out;
        }
        rc = 0;
    }

out:
    if (col.events)
        fclose(col.events);
    if (rc != 0)
        unlink(seal_tmp);
    if (rb)
        ring_buffer__free(rb);
    for (int i = 0; i < nlinks; i++)
        bpf_link__destroy(links[i]);
    free(links);
    free(per_cpu);
    free(cpu_ids);
    if (obj)
        bpf_object__close(obj);
    return rc;
}
