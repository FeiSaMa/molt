#ifndef MOLT_L3_OBSERVER_EVENT_H
#define MOLT_L3_OBSERVER_EVENT_H

#include <stdint.h>

/* Synthetic JSON schema 1. Logical fields only, never serialize C padding.
 * case_id maps to JSON "case". Source and kind use their symbolic names.
 * task_seq orders an issuer across CPU migrations. 0 denotes no issuer.
 */
#define L3_SCHEMA 1
#define L3_LABEL_SIZE 65

enum l3_source { L3_EVENTS, L3_JOBS, L3_RECEIVER, L3_WATCHDOG };
enum l3_kind {
    L3_BIRTH, L3_EXIT, L3_FORK, L3_RETURN, L3_OPEN, L3_CLOSE,
    L3_CONNECT, L3_SUBMIT, L3_DISPATCH, L3_HANDOFF,
    L3_ACCEPT, L3_REQUEST, L3_EOF, L3_DRAIN, L3_CLEAN
};

struct l3_header {
    char run[L3_LABEL_SIZE], leg[L3_LABEL_SIZE], case_id[L3_LABEL_SIZE];
    uint64_t epoch;
    enum l3_source source;
    uint64_t seq, cpu, ktime_ns;
    enum l3_kind kind;
    uint64_t task_id, call_id;
    int64_t rc;
    uint64_t valid_bits, task_seq;
};

/* Bit i corresponds to field i in declaration order. Omitted = N/A,
 * required but unknown = invalid evidence. IDs are generations, not pointers.
 * ns_ids is an index into a namespace tuple table reserved for later profiles.
 */
struct l3_payload {
    uint64_t parent_id, exec_epoch, ns_ids, flags, fd, files_id, ofd_id, sk_id;
    uint64_t conn_id, peer, offset, len, job_id, request_id;
};

struct l3_event {
    struct l3_header header;
    struct l3_payload payload;
};

#endif
