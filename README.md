# molt

**Keep every agent run tied to the exact workspace it used.**

Prompts, configuration, and tool definitions change over time. When a job reads
the active files directly, it can be hard to reproduce what that job actually
saw. molt versions those local files, records why a version changed, and lets a
job read a pinned snapshot for its entire run.

![Molt terminal demo showing a version save, its transaction receipt, and the pinned configuration in Tree](docs/assets/molt-workspace-demo.gif)

*Synthetic workspace recorded with the v1.2.0rc9 terminal UI. No model account is needed.*

[简体中文](README.zh-CN.md) · [Project quickstart](docs/operations/project-quickstart.md) · [Releases](https://github.com/FeiSaMa/molt/releases) · [Wiki](https://github.com/FeiSaMa/molt/wiki)

## What molt helps with

- Save prompts, configuration, and tool definitions as one versioned workspace.
- Pin a snapshot when a job starts, so later edits do not change that job's inputs.
- Branch, compare, merge, or roll back local workspace versions.
- Inspect save receipts and audit records, then recover an interrupted request by its original request ID.

molt manages local workspace state. It does not run your agent or make external
business actions transactional. See [architecture and boundaries](docs/architecture.md).

## Try it

The [Linux x86_64 v1.2.0rc10 prerelease](https://github.com/FeiSaMa/molt/releases/tag/v1.2.0rc10)
provides deb, rpm, and Arch packages. It requires glibc 2.43+ and Python 3.11+.
Packages are unsigned. Download your package and `SHA256SUMS` from the release,
verify the package, then install it with your distribution's package manager:

```bash
sha256sum --check --ignore-missing SHA256SUMS
```

Then use the command for your distribution:

| Distribution | Install command |
| --- | --- |
| Arch | `sudo pacman -U ./molt-1.2.0rc10+git3e7d01b-1-x86_64.pkg.tar.zst` |
| Debian / Ubuntu | `sudo apt install ./molt_*.deb` |
| Fedora / RHEL | `sudo dnf install ./molt-*.rpm` |

The release page lists the exact asset names and checksums.

For a no-account, synthetic walkthrough from source, follow the
[project workspace quickstart](docs/operations/project-quickstart.md). It saves
a prompt and config together, demonstrates pinned reads before and after a
rollback, and shows the audit reason.

## Develop from source

On Linux, install Bash, jq, [uv](https://docs.astral.sh/uv/), Rust via
[rustup](https://rustup.rs/), and Python 3.12.13. Then clone the repository and
build the Python environment and Rust kernel:

```bash
git clone https://github.com/FeiSaMa/molt.git
cd molt
PYTHONDONTWRITEBYTECODE=1 uv sync --locked --python 3.12.13
cargo build --locked -p molt-kernel
```

Run the synthetic project example:

```bash
bash examples/project-workspace.sh .venv/bin/molt target/debug/molt-kernel
```

See [contributing](CONTRIBUTING.md) for focused tests, checks, and review
expectations and [AGENTS.md](AGENTS.md) for project rules.

## Project map

| Start here | For |
| --- | --- |
| [Project quickstart](docs/operations/project-quickstart.md) | A runnable local workflow with synthetic files |
| [Architecture](docs/architecture.md) | Components, transaction boundary, and current limitations |
| [Project CLI guide](docs/operations/version-cli.md) | Workspace setup, saves, branches, pinned reads, and recovery |
| [Kernel CLI](docs/operations/kernel-cli.md) | Kernel commands and transaction behavior |
| [Contributing](CONTRIBUTING.md) | Development setup, validation, and pull requests |
| [Documentation map](docs/README.md) | Unified navigation, reading paths, and document authority table |
| [Isolated CPU inference diagnostic](docs/operations/c1-equivalent-evidence.md#隔离角色内-cpu-推理诊断) | Opt-in local calibration with separate binary and model pins |

Operations · [Kernel service](docs/operations/molt-kernel-systemd.md) · [Synthetic versions](docs/operations/synthetic-versions.md) · [Backup and restore](docs/operations/v2-backup-restore.md) · [Legacy state archive](docs/operations/kernel-cli.md#旧状态归档)

## Current release status

v1.2.0rc10 is a prerelease for Linux x86_64. The TUI includes a working Chat
path and a Versions path backed by the local workspace CLI. Other panels use
mock data in this candidate. See the [release notes](docs/releases/1.2.0rc10.md)
and [architecture status](docs/architecture.md) for the precise scope.
