# molt

**让每次 Agent 运行都对应它实际使用的工作区版本。**

提示词、配置和工具定义会持续变化。如果作业直接读取活动文件，事后就很难复现它当时看到的内容。molt 为这些本地文件建立版本，记录每次变更的理由，并允许作业在整个运行期间读取固定快照。

![Molt 终端演示，展示版本保存回执以及 Tree 中固定的配置](docs/assets/molt-workspace-demo.gif)

*该演示使用合成工作区，录制于 v1.2.0rc9 终端界面，无需模型账号。*

[English](README.md) · [项目快速开始](docs/operations/project-quickstart.md) · [发行版](https://github.com/FeiSaMa/molt/releases) · [Wiki](https://github.com/FeiSaMa/molt/wiki)

## molt 能解决什么

- 将提示词、配置和工具定义一起保存为工作区版本。
- 作业启动时固定一个快照，后续编辑不会改变该作业读取的输入。
- 对本地工作区分支、比较、合并或回退。
- 查看保存回执和审计记录，并用原 request ID 恢复中断的请求。

molt 管理的是本地工作区状态，不负责运行 Agent，也不让外部业务操作具备事务性。详见[架构与边界](docs/architecture.md)。

## 立即体验

[Linux x86_64 v1.2.0rc10 预发布版](https://github.com/FeiSaMa/molt/releases/tag/v1.2.0rc10)
提供 deb、rpm 和 Arch 安装包，要求 glibc 2.43+ 与 Python 3.11+。安装包未签名。请从发行页面下载对应安装包和 `SHA256SUMS`，校验安装包后再用发行版包管理器安装。发行页面提供准确的文件名和校验值。

先校验下载的安装包：

```bash
sha256sum --check --ignore-missing SHA256SUMS
```

再选择对应发行版的安装命令：

| 发行版 | 安装命令 |
| --- | --- |
| Arch | `sudo pacman -U ./molt-1.2.0rc10+git3e7d01b-1-x86_64.pkg.tar.zst` |
| Debian / Ubuntu | `sudo apt install ./molt_*.deb` |
| Fedora / RHEL | `sudo dnf install ./molt-*.rpm` |

想在无需账号的情况下从源码体验，请运行[项目工作区快速开始](docs/operations/project-quickstart.md)。示例会一起保存提示词和配置，演示回退前后的固定快照读取，并查看审计理由。

## 从源码开发

在 Linux 上准备 Bash、jq、[uv](https://docs.astral.sh/uv/)，通过
[rustup](https://rustup.rs/) 安装 Rust，并准备 Python 3.12.13。然后克隆仓库并构建 Python 环境和 Rust kernel：

```bash
git clone https://github.com/FeiSaMa/molt.git
cd molt
PYTHONDONTWRITEBYTECODE=1 uv sync --locked --python 3.12.13
cargo build --locked -p molt-kernel
```

使用合成项目示例：

```bash
bash examples/project-workspace.sh .venv/bin/molt target/debug/molt-kernel
```

[贡献指南](CONTRIBUTING.md)说明定向测试、完整检查和 Pull Request 要求，[AGENTS.md](AGENTS.md)说明项目协作约定。

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [项目快速开始](docs/operations/project-quickstart.md) | 使用合成文件运行本地工作流 |
| [架构](docs/architecture.md) | 组件职责、事务边界和当前限制 |
| [项目 CLI 手册](docs/operations/version-cli.md) | 工作区初始化、保存、分支、固定读取和恢复 |
| [Kernel CLI](docs/operations/kernel-cli.md) | Kernel 命令与事务行为 |
| [贡献指南](CONTRIBUTING.md) | 开发环境、验证和评审约定 |
| [文档导航](docs/README.md) | 统一入口、阅读路径与文档权威职责表 |

运维文档 · [内核服务](docs/operations/molt-kernel-systemd.md) · [合成版本](docs/operations/synthetic-versions.md) · [备份与恢复](docs/operations/v2-backup-restore.md) · [旧状态归档](docs/operations/kernel-cli.md#旧状态归档)

## 当前发行状态

v1.2.0rc10 是 Linux x86_64 预发布版。TUI 中 Chat 有可用路径，Versions 路径由本地工作区 CLI 提供支持；该候选版的其他面板使用 mock 数据。具体范围见[发行说明](docs/releases/1.2.0rc10.md)和[架构文档](docs/architecture.md)。
