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
| 把周期和临时改约的代价告诉用户 | `python -m caldesk.cli cost`，规则见 `caldesk/policy.py` |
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
python -m caldesk.cli cost                  # 查看代价规则
python -m caldesk.cli demo sample_calendars # 跑通完整情节并写出 ICS
python -m unittest discover -s tests -v     # 36 个测试
python3 known_issues/room.py                # D3：换屋回单↔对外房间核对
python3 known_issues/rebook.py              # D2：最新合法改时覆盖旧时间
python -m caldesk.cli audit                 # 回单↔真实对外 ICS 范围审计
python -m caldesk.cli verify-partition sim_output
                                            # 隔断信任分区×投屏隔离模拟、
                                            # 两类变异验证并落盘 SVG/HTML/JSON/MD
```

隔断/投屏子系统的完整题面应答（移动前拿哪份使用保证、授权何时结束与
缩窄、迟报切换与节目承诺、变异证据）见 **[PARTITION.md](PARTITION.md)**；
合成图形产物在 `sim_output/`（`partition_sim.html` 可逐步播放，
`partition_storyboard.svg` 为关键帧故事板）。母题 pristine 提交
`e99b49a` 已挂参考工作树 `.reference/motif/` 供逐文件对比。

## 目录

```
caldesk/
  time_utils.py   时区、夏令时 VTIMEZONE、WEEKLY 展开、RFC5545 折行
  ical.py         iCalendar 读取（RRULE/例外/取消/EXDATE）与写出
  model.py        Room / Series / Override（含生效房间）/ Receipt（含 new_room）/ InternalArchive
  booking.py      占用冲突、改约权、报价锁定、原子两场预订；同实例最新回单 upsert
  external.py     外借匿名连续区段日历与防泄露自检
  policy.py       周期/临时改约代价与报价
  notices.py      外借日历更新通知板
  scenario.py     题面完整情节
  evidence.py     合法换屋回单 ↔ 真实对外 ICS 的范围证据审计（D2/D3）
  partition.py    可移隔断回报状态机、信任分区世代、短时显示租约、独立投屏隔离控制
  simulate.py     合成接待中心主线/改回情节与 M1/M2 变异验证总装
  graphics.py     纯标准库 SVG 故事板、HTML 逐步播放器、文本轨迹
tests/            36 个测试：原 18 个 + 范围证据回归 6 个 + 隔断/投屏 12 个
known_issues/     题面指定核对脚本 room.py（D3）/ rebook.py（D2），现已通过
sample_calendars/ demo 落盘的 5 份 ICS（修复后与母题逐字节一致）
sim_output/       隔断模拟的 SVG/HTML/JSON/TXT 与 verification 报告（运行命令生成）
PARTITION.md      隔断使用保证、租期/授权生命周期、迟报策略与变异验证说明
.reference/motif/ 母题初始提交的 git 参考工作树
```

## 已知缺陷修复（D2/D3，范围证据）

`known_issues/` 两份脚本对应两个“合法回单已确认、对外范围仍旧”的缺陷，
均已修复并由 `tests/test_scope_evidence.py` 固化：

- **D3（room.py）**：换屋回单确认把实例改到 `接待室A`，但旧模型的
  `Override` 不携带房间、外借 LOCATION 恒取主事件原房（接待室B）。
  现在例外携带生效房间、回执记录 `new_room`、iCalendar 例外往返保留
  LOCATION，对外区段与回单逐字一致。
- **D2（rebook.py）**：同一原实例第二次合法改时追加了第二条 Override，
  `override_for` 命中第一条，对外停在第一次时间。现在同一 `recurrence_id`
  以最新合法回单替换例外（回执流水仍 append-only），外借日历跟随最新
  确认时间。
- `caldesk.evidence.audit_scope` 直接解析真实导出 ICS 做回单级审计，
  `python -m caldesk.cli audit` 可复现“全部一致”。

## 隔断信任分区与投屏隔离（扩展题面）

在预约台信息边界之上新增一层**场地侧信任分区租期 + 独立投屏隔离控制**
（详见 [PARTITION.md](PARTITION.md)）：

1. 隔断实际位置只由到位/运动/收起回报推导为 `DIVIDED/JOINED/PARTIAL/
   UNKNOWN` 与逐区分代；
2. 短时显示租约由“最新合法换屋回单的房间范围”和“已确认分区”共同签发，
   绑定屏/密级/来源分区/角色/节目/世代/有效期，TTL 默认 120s 可续；
3. 投屏控制器独立持有两边本地输入、发布角色与只追加的公共资料台账，
   每次切屏重采分区并复验；实际封禁未确认串区、私密上共用屏、改回后
   旧世代陈旧请求、撤权后的继续投放；
4. 主线保留一条全程连续的获准私密显示（北室，经三次续期跨过南室迟报）
   与一条公共演示；另跑“只改隔断回报”和“分区不变只撤投屏人授权”两个
   变异，结论从 `sim_output/verification.json` 与图形产物中直接可读，
   11 项验证全部通过。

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
