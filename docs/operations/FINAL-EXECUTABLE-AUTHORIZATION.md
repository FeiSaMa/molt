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
"${ctl[@]}" prepare
sudo "${ctl[@]}" preview
read -r -p 'confirm digest: ' digest
sudo "${ctl[@]}" approve --confirm "$digest"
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

## 真实单次签令（当前关闭，真实接线与独立验收后填写）

按 [ADR-0053](../decisions/0053-bounded-real-transport-and-isolation-preparation.md) 执行。合成摘要和命令仅限演练。

- [ ] 宿主、网络、凭据、计费及回执复核证据 ___，独立复核人及可信渠道 ___，执行前余额与账单时间 ___。
- [ ] UTC 起止 ___，版本 ___，Run ___，原请求键 ___，对象、输入和双侧请求摘要 ___。
- [ ] 独立审批人姓名、UID、确认摘要、决定与 UTC ___。FeiSaMa 明示单次开始指令及 UTC ___。
- [ ] 停机人及 UTC ___，吊销凭证 ___，执行后余额与逐笔核账 ___，未知冻结与原键 ___。
- [ ] 保管人、私库、独立锚点及交接签收时间 ___，复审日期 ___。
