# BF1 HTTP 采样

六份 JSON 来自同一玩家的 GameTools PC 脱敏快照，采集于 2026 年 12 月 6 日。采集使用 `playerid`、`platform=pc` 和 `lang=zh-cn`，在端点支持时加 `format_values=false`。这里保留阶段一的原始脱敏文件，包括有效的零、空数组以及已替换的账户和素材链接。测试直接读取这六份文件，运行时无需实验目录和外部网络。
