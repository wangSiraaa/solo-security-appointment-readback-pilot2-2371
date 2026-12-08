# caldesk —— 合用接待室的预约台与外借匿名日历

两家虚构咨询室合用几间接待室。当事人地址、主题、与谁约见只留在各自馆内；
受托预约台只能取得**房间占用**和**自己名下预约的改约能力**。

本项目用纯 Python 标准库实现，并以测试逐条兑现题面要求。

## 隐喻 → 实现对照

| 题面表述 | 实现位置 |
| --- | --- |
| 馆内能导入 iCalendar 的周期事件、按原实例改时的例外和取消项 | `caldesk/ical.py`：RRULE 主事件、`RECURRENCE-ID` 改时 VEVENT、`STATUS:CANCELLED` + `EXDATE`，读取器可完整导回（`tests/test_icalendar.py`） |
| 交出在另一账户确能打开的外借日历 | `ExternalLender.export()`：标准 VCALENDAR、全 UTC、无 VTIMEZONE 依赖，读取器可展开为普通事件 |
| 只可取得房间占用与自己名下改约权 | `BookingEngine.room_busy()` 只回区间；`reschedule_instance/cancel_instance` 校验 `series.owner == desk_id`，越权即 `BookingError` |
| 两套内档只换私人标题或同段互换客人，外借件无法分辨 | 外借件仅由“房间+起止时间”哈希出稳定 UID；`test_private_title_or_guest_swap_is_indistinguishable` 断言逐字节相同、通知序列相同 |
| 稳定标识、例外条数、更新通知也不能分辨 | 外借件无 RRULE/RECURRENCE-ID（例外条数恒为 0）；纯私人改动不产生通知（`NoticeBoard`） |
| 按预约期重建只含匿名占用的连续区段（方案一） | `ExternalLender._merge()` 合并相交/背靠背区间，每段一个匿名 VEVENT，标题恒为“占用” |
| 具名改约留给独立经办回执 | `model.Receipt`：含客人、动作、费用，仅存馆内档案，不进外借件 |
| 按日发与可调整余量绑定的房间报价，报价期内兑现 | `policy.make_quote()` + `BookingEngine.place_hold()`：24h 有效期内锁定余量，过期才释放 |
| 把周期和临时改约的代价告诉用户 | `python3 -m caldesk.cli cost`，规则见 `caldesk/policy.py` |
| 无障碍房 + 连续两次同一口译员，两场都订妥再通知 | `BookingEngine.book_two_slots()`：原子提交，任一失败全部回滚；口译员占用独立登记 |
| 跨一次夏令时切换，周期挂钟时间不变 | `America/New_York` + 规则化 `VTIMEZONE`；10-21 10:00 输出 14:00Z（EDT），11-04 10:00 输出 15:00Z（EST） |
| 把一次挪到与另一实例同日；只撤一个原实例，检查另一单 | `test_move_one_instance_onto_same_day_then_cancel_one_original`：取消以 UID+RECURRENCE-ID 精确命中，南馆 14:00 一单照常可入住 |
| 还原馆内材料，只改口译员已占的半小时；已购房间不可重复占用 | `test_restore_archive_then_only_move_interpreters_half_hour`：重叠预订被拒，平移到空闲半小时后成功，原售出占用保留 |

## 代价规则（方案一）

- 新周期预约：提前 **7 天**受理，免改约费；不足 7 天转临时预订。
- 周期内单实例改时/取消：提前 **48 小时免费**（每实例一次）；
  24–48 小时收半日房费 300；不足 24 小时收全日房费 600。
- 临时预订：提前 24 小时标准价；不足 24 小时加收 50%。
- 报价有效期 24 小时，期内锁定余量按报价兑现。

## 使用

```bash
python3 -m caldesk.cli cost                  # 查看代价规则
python3 -m caldesk.cli demo sample_calendars # 跑通完整预约情节并写出 ICS
python3 -m caldesk.cli rollcall-demo /tmp/rollcall # 跑通匿名清点封账并写出核验 JSON
python3 -m unittest discover -s tests -v      # 33 个测试
python3 known_issues/room.py                 # 换房公报短例（已修复）
python3 known_issues/rebook.py               # 第二次改约替换公报短例（已修复）
```

## 目录

```
caldesk/
  time_utils.py   时区、夏令时 VTIMEZONE、WEEKLY 展开、RFC5545 折行
  ical.py         iCalendar 读取（RRULE/例外/取消/EXDATE）与写出
  model.py        Room / Series / Override / Receipt / InternalArchive
  booking.py      占用冲突、改约权、报价锁定、原子两场预订
  external.py     外借匿名连续区段日历与防泄露自检
  policy.py       周期/临时改约代价与报价
  notices.py      外借日历更新通知板
  scenario.py     预约完整情节
  rollcall.py     匿名演练清点：版本化范围、权限、签发/挂起/撤销、核验入口
  rollcall_scenario.py 清点封账端到端演示与 JSON 核验材料
tests/            33 个测试，覆盖预约、日历、换房对齐与清点封账
known_issues/     两个换房/重复改约复现短例（现已全部通过）
sample_calendars/ demo 落盘的 5 份 ICS
```

## 设计要点

1. **信息边界**：引擎只持有房间忙闲与 owner 判定，外借器写出前做
   `assert_leaks_no_private_data` 自检（人名、标题、RRULE、ATTENDEE、
   RECURRENCE-ID 一律不得出现）。
2. **不可分辨性**：外借 UID = `sha256(房间|UTC起|UTC止)`，与馆内 UID、
   客人、标题无关；相同占用输入必然产生逐字节相同的外借件。
3. **时间语义**：内部一律本地挂钟时间 + 固定时区，写出时才转 UTC，
   因此夏令时切换后“每周三 10 点”仍是本地 10 点。
4. **原子性**：两场口译请求先暂存、全部成功才落地；失败时口译员占用
   与房间预订一起回滚。

## 匿名消防演练清点封账

题面给出两条合法路线：正式签有限范围的阶段结论，或集中复核后一次性签全集。
本项目选择并实现**按区域签署有限范围阶段结论**：它能在晚到换房、权限撤销和
多区计数不相容时，让合规区域先留下可第三方核验的结果，而不是被一个错误的
全区声明一起拖垮。

核心实现位于 `caldesk/rollcall.py`：

- `PlacementManifest` / `Placement`：只包含稳定场次键、区域、起止时间和
  版本摘要；签署范围 `SigningScope` 由“确已迁入的房位 + 演练轮次/阶段”生成。
- `AuthorityRegistry`：分别核验 `ROLLCALL_LEAD`、`CONCLUSION_PUBLISHER`、
  `INDEPENDENT_AUDITOR`、`EXTERNAL_LIAISON` 在操作时刻对具体区域的权限；
  撤销只设置 `revoked_at`，不抹除历史授权证据。
- `RollCallLedger` / `RecountMaterial`：模拟人员签到明细只保存在馆内台账；
  证书只保存应到、实到、缺到和台账哈希。
- `SealService`：执行草稿校验、负责人签发、发布岗外发、异议挂起、异议恢复/
  撤销、待外发版本撤销、房位版本同步和多区相容性检查。
- `ExternalCountPortal`：外部联络席只能读取其授权区域的 `PublicCountView`，
  输出字段不含签到 token、签到时间或个人记录。
- `PublicVerificationEntry`：第三方可按结论 ID/版本核验 HMAC 证书、签署时
  权限、发布回执、当前房位版本和覆盖区域；`current_sealable=True` 才表示
  该版本可作为本轮有效封账。

关键裁决规则：

1. **换房先对齐**：`Override.room` 记录改房后的真实房间，外借公报的
   `LOCATION` 与清点范围都从该有效房位生成；同一 `RECURRENCE-ID` 的第二次
   accepted 改约替换当前例外，旧经办回执仍留在内档。
2. **房位变更即复点**：同一稳定场次从 A 区迁到 C 区后，`synchronize_placements()`
   将旧 A 结论标记为 `SUPERSEDED`。旧版签名仍可验证、可按授权回查，但
   `placement_current=False`、`current_sealable=False`，不能替代 C 区新复点。
3. **撤权即时生效**：草稿签发时重新检查权限；负责人签权被撤后，未签草稿
   不能继续签发。已经如实发布的旧版按签署时刻权限验证，不因后来撤权而被
   改写为伪造记录。
4. **异议与撤销**：开放异议使结论进入 `SUSPENDED`，外部联络席不再取得现行
   结论；驳回可恢复 `PUBLISHED`，成立则转为 `REVOKED`。已签发未发布版本可由
   审核岗 `revoke_pending()` 撤销，之后不能发布。
5. **不相容不签全区**：`compatibility_report()` 检查现行状态、签名/材料、
   开放异议、旧房位摘要、区域重复、场次覆盖重叠和必填区域缺失。任何冲突都会
   阻止 `issue_full_coverage()`；单区阶段结论仍保持有效。兼容且互不重叠时，
   才允许生成带哈希签名的 `FullCoverageDeclaration`。

运行演示：

```bash
python3 -m caldesk.cli rollcall-demo /tmp/rollcall-demo
```

演示中的最终可封账结论是 `CONC-COMMUNITY-C@接待室C`（22/22，
`current_sealable=True`）；旧的 `CONC-COMMUNITY-A` 因 A→C 已生效而只能授权
回查；一组共享场次的 A/B 冲突结论会阻止覆盖 A/B/C 的全区声明。
