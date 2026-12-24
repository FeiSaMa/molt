"""Run the synthetic OpenCode or Codex E2 diagnostic with pinned local components."""

from . import real_r


def main(argv=None):
    return real_r.main(argv, e2=True)


if __name__ == "__main__":
    raise SystemExit(main())
