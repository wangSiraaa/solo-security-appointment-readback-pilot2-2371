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
| 连续两次合法改期的回条都已签，公报却仍发布第一次时间（D2） | `Series.override_for()` 按 `SEQUENCE` 取同一 RECURRENCE-ID 的**最新**例外，历史例外全部保留；`known_issues/rebook.py` 与 `tests/test_bulletin.py::RebookFixTests` 双验收 |
| 合法换房的改期必须把目标房间发布到公报（D3） | `Override.room_name` 携带确认目标房，`InternalArchive.all_occupancy()` 归到目标房间，iCal 例外 LOCATION 往返保留；`known_issues/room.py` 验收 |
| 每次发布绑定实际时间窗、连续版本来源、明确停止承认的旧版与可独立核验的签发凭据 | `caldesk/bulletin.py`：`BulletinAuthority.publish()` 签发 HMAC-SHA256 `BulletinCredential`（version 单调、`prev_digest/chain_digest` 哈希链、`retired_versions`、`issued_at/authority_until/覆盖窗`），令牌 JSON 可跨馆传递并由接收端自验 |
| 接收端握信任发布人范围、曾确认最低版本、当班接待权限 | `TrustStore`（锚点/接班委托/撤销）+ `SyncNode`（高水位单向推进、退役清单、离线基准）+ `DutyRoster`（人/范围/房位/班次） |
| 凭据落地新版本、拒绝过期公报作新承诺依据、先前签发历史可查 | `SyncNode.receive()` 分类拒绝；`open_commitment()` 四重闸门；`history()`/`version()` 保留全部已签发版本；`LocalCommitment` 旧版承诺始终可兑现 |
| 相同有效包固定，却撤销一位发布者的接班信任 | `TrustDelegation` 签名接班 + `TrustStore.revoke_succession()`；`tests/test_bulletin.py::TrustAndSuccessionTests` 断言同令牌改判 `SUCCESSOR_REVOKED`、状态不动、原锚点仍受理 |
| 短时离线班：有限期可信基准 + 拒收更旧版本（题面路线一） | `SyncNode.adopt_baseline(until=)`/`pin_offline_baseline()`；近两次公开版本窗 `PublicBulletinFeed(2)`；`caldesk/bulletin_demo.py` 三幕走查 + `tests/test_bulletin.py::OfflineWalkthroughTests` |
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
python3 -m caldesk.cli demo sample_calendars # 跑通完整情节并写出 ICS
python3 -m caldesk.cli bulletin                # 公报凭据/版本链/离线同步三幕走查
python3 -m unittest discover -s tests -v        # 44 个测试（含两份 known_issues 脚本子进程守卫）
python3 known_issues/rebook.py                # D2 复现/验收：第二次改期时间必须发布
python3 known_issues/room.py                  # D3 复现/验收：换房后目标房间必须发布
```

> 环境里若只有 `python3`，请用 `python3`（本机 `python` 不存在）。

## 目录

```
caldesk/
  time_utils.py      时区、夏令时 VTIMEZONE、WEEKLY 展开、RFC5545 折行
  ical.py            iCalendar 读取（RRULE/例外/取消/EXDATE）与写出
  model.py           Room / Series / Override（含 room_name）/ Receipt / InternalArchive
  booking.py         占用冲突、改约权、报价锁定、原子两场预订
  external.py        外借匿名连续区段日历与防泄露自检
  policy.py          周期/临时改约代价与报价
  notices.py         外借日历更新通知板
  scenario.py        题面完整情节
  bulletin.py        公报签发凭据（HMAC）、哈希版本链、信任名册/接班委托、
                     当班权限、同步端、本地承诺与拒绝类别
  bulletin_demo.py   改期链 / 离线班次路线一 / 接班撤销三幕可执行走查
  cli.py             cost / demo / bulletin 三个入口
tests/               44 个测试：原有 18 条 + test_bulletin.py（24）
                     + test_known_issue_repros.py（子进程守卫两份复现脚本）
known_issues/
  rebook.py          D2：同一原实例第二次合法改期后必须发布最新时间
  room.py            D3：合法换房后公报必须出现目标房间
sample_calendars/    demo 落盘的 5 份 ICS
```

## 忙闲公报的版本治理（`caldesk/bulletin.py`）

公报包**只含合成房位与时间段**（`BulletinSlot(room, start, end)`），与外借
日历同一信息边界：没有人名、主题、馆内 UID。在此之上解决“收到公报还要
离线接单，怎么知道没有退回过期版本”：

1. **发版端绑定四件事**：`BulletinAuthority.publish()` 每次发布产出一张
   `BulletinCredential`——实际签发时刻 `issued_at`、内容覆盖窗
   `coverage_start/end` 与可选权威有效期 `authority_until`；单调 `version`；
   `prev_digest` 指向上一版 `chain_digest`，本版链摘要 =
   `SHA256(前驱链摘要 || 规范核心声明摘要)`；`retired_versions` 是发布方
   明确停止承认的旧版清单；全部声明用 HMAC-SHA256 签名（纯标准库）。
   令牌是规范 JSON，接收方持密钥即可 `parse_token` + `verify_signature`
   + `verify_chain_binding` 独立核验，无需回连发版端。
2. **接收端握三样东西**：`TrustStore`（发布人密钥登记、直接信任锚与公报
   范围、签名的 `TrustDelegation` 接班委托、`revoke_succession`/
   `revoke_publisher` 撤销）；版本高水位 `effective_version`（只单向推进）
   与退役集合；`DutyRoster`（经办人 × 公报范围 × 房位 × 班次时间）。
3. **落地与接单闸门**：`SyncNode.receive()` 依次核验签名→链绑定→信任/范围
   →同版冲突/幂等→退役→回退→链衔接，任一不过抛 `BulletinRejected(code)`
   且状态不变；`open_commitment()` 再查当班权限、凭据权威窗、离线基准
   期限、时段是否逐字属于现行包、是否重复占段。旧版下已签给顾客的事项是
   `LocalCommitment`（记录 `based_on_version` 与来源链摘要），公报退役/
   推进都不影响 `redeem_commitment()` 兑现，承诺台账与 `history()` 里的
   已签发版本始终可查。
4. **拒绝类别（稳定代码，`REJECTION_CATALOG` 附中文说明）**：
   `BAD_SIGNATURE`、`UNKNOWN_PUBLISHER`、`PUBLISHER_NOT_TRUSTED`、
   `PUBLISHER_REVOKED`、`SUCCESSOR_REVOKED`、`SCOPE_NOT_TRUSTED`、
   `VERSION_ROLLBACK`、`VERSION_RETIRED`、`VERSION_CONFLICT`、
   `CHAIN_BROKEN`、`CREDENTIAL_AUTHORITY_EXPIRED`、
   `OFFLINE_BASELINE_EXPIRED`、`DUTY_NOT_AUTHORIZED`、
   `SLOT_NOT_IN_BULLETIN`、`SLOT_ALREADY_COMMITTED`、
   `COMMITMENT_NOT_FOUND`、`COMMITMENT_ALREADY_REDEEMED`；
   同凭据重复送达记 `DUPLICATE_VERSION`（幂等，不拒绝）。

### 离线班次选择：路线一（有限期可信基准 + 拒收更旧版本）

`python3 -m caldesk.cli bulletin` 的第二幕完整走查（时钟固定在
2026-11-01/02）：换班前 07:55 同步端 `adopt_baseline(v3, until=12:00)`
带走有限期基准；离线 10:00 经本地共享送达的公开窗口只有近两版 `[v3,v4]`
（`PublicBulletinFeed(recent=2)`），v4 凭链衔接落地；共享目录里的 v1 副本
判 `VERSION_RETIRED`（v3 已点名退役），v2 副本判 `VERSION_ROLLBACK`
（低于高水位 4）；10:30 当班接待按 v4 新时段合法离线接单；11:30 旧版 v1
下签给顾客 A 的 `C-OLD-1` 正常核销；12:05 基准期限过后新承诺判
`OFFLINE_BASELINE_EXPIRED`；14:00 回联网 `reconnect()` 后拉到现行 v5，
有效版 3→4→5 单向推进，迟到的 v1/v2 再次被拒、v3 幂等。

另一备选路线（暂存离线收件、等可确认现行版再使新增承诺生效）所需的
“先缓存令牌、核验通过才落地”由 `try_receive()` + 令牌字符串管道天然支持：
未核验/被拒的令牌只留在 `inbox` 记录，不进版本状态。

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
