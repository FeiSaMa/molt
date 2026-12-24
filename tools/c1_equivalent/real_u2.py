"""Observe one synthetic OpenCode pending acknowledgment with no terminal result."""

from functools import partial

from . import real_r, real_u1

assess = partial(real_u1.assess, pending_drop_result=True)
run_case = partial(real_u1.run_case, pending_drop_result=True)


def main(argv=None):
    return real_r.main(argv, u2=True)


if __name__ == "__main__":
    raise SystemExit(main())
