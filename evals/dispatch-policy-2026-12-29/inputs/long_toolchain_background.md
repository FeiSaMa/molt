# Synthetic input — long toolchain background execution

- 场景：虚拟的长测试/构建任务，输出日志可落盘到仓库外测试目录。
- 约束：记录 PID、用途与清理方式；保留原命令退出码。
- 交付：启动/监控/清理/恢复步骤与证据路径。
