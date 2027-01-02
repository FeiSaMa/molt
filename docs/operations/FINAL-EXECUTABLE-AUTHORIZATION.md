# FeiSaMa 单次执行单

## ThinkPad 一次性离线验收

从已复核、不可被非授权用户改写的仓库根执行。核对脚本 owner 和账户、空目标、专组及 systemd 单元。仅安装 mock。异常即停，保留原根。

```bash
umask 077
work=$(mktemp -d)
vault=$(mktemp -d)
PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --python 3.12.13 python -I -B scripts/bounded_host_preflight.py --work "$work" --vault "$vault"
bash scripts/bounded_host_setup.sh --dry-run
sudo /usr/bin/bash scripts/bounded_host_setup.sh --apply
sudo systemctl cat molt-egress.service
```

重新登录使组生效，当日执行。独立审批人亲自操作两条 sudo 审批命令，核对两侧计划及可信摘要后输入 confirm。

```bash
set -eu
umask 077
id
repo=/opt/molt-egress
cd "$repo"
sudo systemctl start molt-egress.service
sudo systemctl status --no-pager molt-egress.service
ctl=(/usr/bin/python3 -B -E -s -S -m scripts.bounded_egress_service)
export PYTHONDONTWRITEBYTECODE=1
WINDOW_START=... WINDOW_END=...  # 实际签令 UTC 窗口，如 2027-01-02T12:35:00+00:00 / 2027-01-02T12:50:00+00:00
"${ctl[@]}" prepare --window-start "$WINDOW_START" --window-end "$WINDOW_END"
sudo "${ctl[@]}" preview --window-start "$WINDOW_START" --window-end "$WINDOW_END"
read -r -p 'confirm digest: ' digest
sudo "${ctl[@]}" approve --confirm "$digest" --window-start "$WINDOW_START" --window-end "$WINDOW_END"
work=$(mktemp -d)
bwrap --die-with-parent --new-session --unshare-user --disable-userns --unshare-pid \
  --unshare-ipc --unshare-uts --unshare-cgroup --unshare-net --cap-drop ALL \
  --ro-bind /usr /usr --ro-bind /bin /bin --ro-bind /lib /lib --ro-bind /lib64 /lib64 \
  --ro-bind /etc/ld.so.cache /etc/ld.so.cache --ro-bind "$repo" /repo \
  --ro-bind /run/molt-egress/control /run/molt-egress/control \
  --bind "$work" /workspace --dev /dev --proc /proc --tmpfs /tmp --clearenv \
  --setenv PATH /usr/bin:/bin --setenv PYTHONPATH /repo --setenv HOME /tmp \
  --setenv PYTHONDONTWRITEBYTECODE 1 --chdir /repo -- \
  /usr/bin/python3 -B /repo/scripts/bounded_bridge_probe.py
```

审批人撤销，保管人另存摘要，停机。紧急停机直接执行最后一条。

```bash
sudo "${ctl[@]}" revoke
"${ctl[@]}" collect --vault /var/lib/molt-custody
sudo systemctl stop molt-egress.service
```

## 共享账户单次风险裁决

- [ ] 已读[账户风险与保管方案](bounded-budget-identity-plan.md)。接受现有共享账户单次暴露（缓存约 ¥14.36 可能全部损失，额外扣款上界未知）___ / 拒绝并保持关闭 ___ / 专户另议 ___。签名与 UTC ___。

## 生产部署前置（当前关闭）

- [ ] 审批身份待裁决。指定独立审批人、可信渠道及签名 ___，或明示接受同一人经 sudo 分饰两角 ___。UID 0 只证明进程身份。共享账户按上节另签。单次预留 ¥1，最多 128 输出 token，账户扣款上界未知。
- [ ] 确认版本、归档 SHA-256、专用 UID、独立复核、同版 mock 验收、隔离和网络负测记录 ___。指派值守、紧急停机、吊销、账单核验及保管人 ___，私库与独立锚点渠道 ___。保留原 mock 副本与状态。复核人确认 completion、SSE、排序校验和清单复算工具可用。
- [ ] 单独授权部署与本地预览 ___。下列命令仅供后续审批，分段停签；本单现在不授权接触真实凭据、访问账户、解析公网或启动生产服务。

### root 部署模板

使用通过上节 mock 验收的宿主和专组，从已验签、root 独占的本版源码根执行。由网络责任人执行前复核 api.deepseek.com 当次解析结果（已接受 DNS 多地址解析，不要求解析唯一）、地址有效性、路由与 TLS 身份，从当次解析中固定一个全球 IPv4 填入 PIN；固定单地址，不自动切换、不重试，变更即停。模板只打印文件，把 STAGE 设为绝对路径且目录为空、仅 root 可写。逐份生成，先审阅再比对。离线演练只用合成参数和临时目录，止于 --check。

```bash
set -eu
umask 077
: "${PIN:?}" "${STAGE:?}"
uid=$(id -u feisama)
egress=$(id -u molt-egress)
py=(/usr/bin/python3 -B -E -s -S)
policy=("${py[@]}" -m scripts.bounded_production "$PIN" "$uid" "$egress")
set -C
for part in molt-production.nft molt-production.service; do
    "${policy[@]}" --render "$part" > "$STAGE/$part"
done
"${policy[@]}" --check "$STAGE"
```

仅获部署授权后继续。源码归档只含受跟踪文件，核实无链接、无本地缓存，目录权限允许出口 UID 只读；安装前须核对 `git ls-files` 与实际文件摘要（当前模板 find 不足以单独证明无本地修改）。当前渲染器把 `--keeper` 绑定为发起 UID（默认 `feisama`）；若指定其他保管人 UID，须修改并重新验收渲染参数，不能用未验收参数直接 collect。先核对空目标、无同名 nft 表、无额外 drop-in、无同 UID 进程、mock 已停。短期凭据由保管人通过受保护通道预置到 /etc/molt-egress/provider，目录 root 0700，普通文件 root 0400，单链接，16–256 字节 ASCII 字母数字、下划线或短横线，无换行。禁止命令行传值。检查仅取元数据。

```bash
set -eu
systemctl stop molt-egress.service
test ! -e /var/lib/molt-production
test ! -e /etc/systemd/system/molt-production.service
mkdir -m 0755 /opt/molt-production
while IFS= read -r -d '' file; do
    test -f "$file" && test ! -L "$file" || exit 1
    install -D -o root -g root -m 0444 "$file" "/opt/molt-production/$file"
done < <(find molt scripts -type f -name '*.py' -print0)
for file in tests/fixtures/p2-4/{completion,captured}.json; do
    install -D -m 0444 "$file" "/opt/molt-production/$file"
done
find /opt/molt-production -type d -exec chmod 0555 {} +
cd /opt/molt-production
"${policy[@]}" --check "$STAGE" --source-metadata
systemd-analyze verify "$STAGE/molt-production.service"
nft --check -f "$STAGE/molt-production.nft"
nft -f "$STAGE/molt-production.nft"
nft list table inet molt_once
install -m 0644 "$STAGE/molt-production.service" /etc/systemd/system/molt-production.service
systemctl daemon-reload
systemctl cat molt-production.service
```

复核专 UID 仅能到 PIN 的 TCP 443，其余 IPv4/IPv6、DNS、代理和旁路拒绝，核对路由、出接口、计数器基线和 cgroup BPF 生效。用隔离替身完成宿主正负测并签名 ___。离线文件比对只证明配置内容。任一控制缺失即停。保持 disabled，禁止并跑、自动启动和重启。仅在部署与本地预览已签、当日短窗口内进行下段。systemd 加载受保护文件，进程在唯一尝试中读取一次。预览后同一服务等待批准。

```bash
systemctl start molt-production.service
systemctl show molt-production.service -p User -p ExecStart -p IPAddressAllow -p IPAddressDeny
ctl=("${py[@]}" -m scripts.bounded_egress_service)
WINDOW_START=... WINDOW_END=...  # 实际签令 UTC 窗口，须与授权单一致且落在审批创建后 3600s TTL 内
"${ctl[@]}" preview --window-start "$WINDOW_START" --window-end "$WINDOW_END"
# 审批阶段：
# sudo "${ctl[@]}" approve --confirm "$digest" --window-start "$WINDOW_START" --window-end "$WINDOW_END"
```

## 执行前单次签令（空白即关闭）

- [ ] UTC 窗口 ___，版本与 unit/nft 摘要 ___，PIN ___，凭据元数据复核 ___，账单与余额基线时间、金额、私库引用 ___。
- [ ] 双方从 /opt/molt-production 运行上节 prepare 和 preview，核对 real-explicit、凭据引用、目标、模型、对象与输入、双侧请求摘要、Run、dispatch、file_approval、confirm ___。当日且审批有效期内绑定一个根、一个键、一次尝试、零重试。
- [ ] 审批人及 UID、决定、签名与 UTC ___。FeiSaMa 明确签署「仅批准上述一次真实派发」及 UTC ___。两项风险裁决与签令齐备后，审批人按离线段的 approve 命令输入真实 confirm，操作者仅执行一次该段 work 与 bwrap 命令，repo 改为 /opt/molt-production，沿用专用 socket。禁止重跑整段或重新启动 mock。

## 执行中观察

记录 UTC ___、OpenCode 请求捕获与双侧摘要/字节 ___、bridge 结果和门禁阶段 ___、审批与派发键 ___、授权尝试数与实际观测 ___、HTTP 与耗时 ___、规范化和 SSE 摘要 ___、出口计数增量 ___。失败或超时立即停止，HTTP 200 仅表示收到相应状态。失败后的放行记录只给出尝试上限，未知项保留 unknown，原键冻结 ¥1，禁止重试。紧急情况跳到 stop，保留原根。

**窗口/持久化门禁事实**：生产 `real-explicit` 审批必须绑定 canonical UTC 窗口 `start/end`（ISO 8601、UTC、`start < end`），窗口写入 decision 并绑定 `confirm` 摘要；窗口 end 必须落在审批创建后 3600 秒 TTL 内。程序在 `dispatch` 进入预算/消费阶段前、授权协调器每次取时、`after_provider_attempt` 前及真正网络发送前检查 `start <= now < end`（start 含、end 不含），并将窗口剩余时间作为传输超时上限：过早、到达/超过 end、跨边界派发在发送前拒绝；若已进入消费后因窗口跨出而在发送前拒绝，不会发出 Provider 请求，但可能留下 unknown/冻结，禁止重试。旧 synthetic/mock 与历史记录保持兼容，不迁移、不改写；未提供窗口的 production 审批被拒绝。完整响应仅因已批准的固定 `integer-sort/v1` 例外以 hex 保存在服务私有 `run/response`（0600，30 天复审），不进入导出清单、日志或仓库，也不扩展至其他任务/模型/输入；业务校验拒绝且通过安全/资源检查的响应另存私有 `run/response-rejected`，否则只保留 `run/diagnostic` 非敏感元数据（验证器版本、拒绝原因、30 天复审），不改变 unknown、冻结、审批、消费或恢复语义。

## 停机与回退

到期、异常或未知也立即撤销、停机、交接，不等账单。正常路径先由审批人 revoke，保管人 collect，记录独立 SHA-256。新终端在 /opt/molt-production 下设置 ctl=(/usr/bin/python3 -B -E -s -S -m scripts.bounded_egress_service)，按标明的身份执行。停机后确认 inactive、禁用自启、专 UID 无进程并吊销凭据。异常停机优先在宿主切断出口，保全证据。回退只使用已验收的独立 mock 单元与原状态，保留生产根、原键及证据。确认停机并吊销后由 root 核对本次表指纹与终值，再单独执行 `nft delete table inet molt_once` 回退网络。

```bash
sudo "${ctl[@]}" revoke
"${ctl[@]}" collect --vault /var/lib/molt-custody
sudo systemctl stop molt-production.service
sudo systemctl show molt-production.service -p ActiveState -p MainPID
sudo nft list table inet molt_once
```

## 执行后验收与签收

- [ ] 停机 UTC、撤销与未知冻结记录 ___。保管人在可信渠道取得 anchor 后运行 `/usr/bin/python3 -B -E -s -S -m scripts.bounded_review "/var/lib/molt-custody/$anchor" "$anchor"`。记录清单锚点、交接双方、独立复核结果与 30 天复审日 ___。
- [ ] 检查实际响应字段兼容性、排序与 SSE、报告模型/版本/指纹、usage/token 自报 ___。response_verified 仅表示本地校验通过。拒收或缺失时记 unknown，并记录派发阶段与可用观测。完整响应（仅固定 integer-sort/v1 例外）保存在服务私有 `/var/lib/molt-custody` 之外的 `/var/lib/molt-production/run/response`（JSON 编码 hex、0600）；独立复算由 root 或 `molt-egress` 角色读取执行，保管人仅持摘要清单与独立锚点，30 天复审/续封由你指定的责任人执行。
- [ ] 核对结束余额、交易流水、实际费用、延迟入账与账户差额 ___。记录凭据吊销时间、回执、控制台失效证明 ___。未知或争议续封。禁止用再次模型调用验证吊销。
