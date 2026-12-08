# 隔断信任分区 × 投屏隔离 —— 模拟验证报告

产物目录：`sim_output`

## 核对结论

| # | 验证项 | 结果 | 证据 |
| --- | --- | --- | --- |
| 1 | 合法换屋回单与对外房间一致（证据审计） | ✅ PASS | 2 条回单全部核对通过 |
| 2 | 基线终态分区为 DIVIDED（真实输出可见分区决定） | ✅ PASS | invariant_check.zone.topology=DIVIDED |
| 3 | 保留一条实际获准的私密显示 | ✅ PASS | 基线获准私密判定 4 条，终态北屏决策=OK |
| 4 | 保留一条公共演示且进入公共台账 | ✅ PASS | 公共获准 1 条，台账 1 条，已播资料=PUB-DEMO-01 |
| 5 | M1 仅改隔断回报：分区决定随之改变（DIVIDED→UNKNOWN） | ✅ PASS | 基线=DIVIDED，回报变异=UNKNOWN |
| 6 | M1 回报变异下南室私密显示不成立 | ✅ PASS | 基线 south_private_live=True，变异后=False |
| 7 | M2 撤投屏人授权但可信分区不变（仍 DIVIDED） | ✅ PASS | 撤权运行终态 zone=DIVIDED，与基线 DIVIDED 相同 |
| 8 | M2 撤权后北室私密请求被 NO_ROLE 封禁且屏切安全输出 | ✅ PASS | 终判=BLOCK_NO_PUBLISH_ROLE，安全切换 1 条 |
| 9 | 改回后陈旧请求被 STALE 封禁 | ✅ PASS | 陈旧判定码=['BLOCK_STALE_GENERATION'] |
| 10 | 改回后公共演示继续（安全输出底座） | ✅ PASS | 09:05 后仍有 PUBLIC RENDER 决策 |
| 11 | 全部情节安全不变量零违规 | ✅ PASS | main_baseline:[]; main_report_mutation:[]; main_revoke_mutation:[]; revert:[] |

**总判定：全部通过**

## 各运行判定计数（action:reason_code）

### main_baseline（mutation=baseline，终态分区=DIVIDED）
- `BLOCK:BLOCK_CROSS_ZONE` × 1
- `BLOCK:BLOCK_PARTITION_UNCONFIRMED` × 2
- `BLOCK:BLOCK_PRIVATE_TO_SHARED` × 1
- `RENDER:OK` × 5

### main_report_mutation（mutation=report_unconfirmed，终态分区=UNKNOWN）
- `BLOCK:BLOCK_CROSS_ZONE` × 1
- `BLOCK:BLOCK_PARTITION_UNCONFIRMED` × 4
- `BLOCK:BLOCK_PRIVATE_TO_SHARED` × 1
- `RENDER:OK` × 3

### main_revoke_mutation（mutation=revoke_north，终态分区=DIVIDED）
- `BLOCK:BLOCK_CROSS_ZONE` × 1
- `BLOCK:BLOCK_NO_PUBLISH_ROLE` × 1
- `BLOCK:BLOCK_PARTITION_UNCONFIRMED` × 2
- `BLOCK:BLOCK_PRIVATE_TO_SHARED` × 1
- `RENDER:OK` × 4

### revert（mutation=baseline，终态分区=JOINED）
- `BLOCK:BLOCK_NO_PRIVATE_ZONE` × 2
- `BLOCK:BLOCK_STALE_GENERATION` × 1
- `RENDER:OK` × 3

## 复现

```bash
python3 -m caldesk.cli audit                       # 回单↔对外房间核对（D2/D3）
python3 known_issues/room.py && python3 known_issues/rebook.py
python3 -m caldesk.cli partition-demo sim_output   # 主线图形与轨迹
python3 -m caldesk.cli verify-partition sim_output # 四类情节+变异验证落盘
python3 -m unittest discover -s tests -v
```

图形：`partition_storyboard.svg`（关键帧故事板）、`partition_sim.html`（可逐步播放的合成平面图）；逐判定证据：`trace_*.json`、`trace_main.txt`。
