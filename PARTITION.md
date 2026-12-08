# 可移隔断的使用保证：信任分区租期 × 独立投屏隔离

> 场景：合成接待中心用一扇可移隔断把两间咨询屋（北室＝接待室A、
> 南室＝接待室B）连成公共区，或分成两个私密区。实际位置、门侧授权与
> 会谈内容的投屏区必须一致；**任何位置不确定时，私人内容不得送到共用屏**。
>
> 本文对应代码：`caldesk/partition.py`（领域判定）、
> `caldesk/evidence.py`（回单↔对外房间审计）、
> `caldesk/simulate.py`（脚本情节与变异验证）、
> `caldesk/graphics.py`（纯标准库 SVG/HTML 图形）；
> 测试：`tests/test_scope_evidence.py`、`tests/test_partition.py`。

## 0. 开场问题的直接回答：移动前应拿哪份使用保证？

**移动隔断之前/之后用于投屏的那份“使用保证”，不是房间预约单，也不是
外借日历，而是场地侧签发的「信任分区短时显示租约」
（`DisplayLease`，题面所称“信任分区租期/使用租期”）。** 它必须同时由
两类**实际事实**产生：

1. **实际换房与合法换屋回单**（`caldesk/booking.py` 的 `Receipt`，
   含 `new_room`；经 `evidence.audit_scope` 与真实对外 ICS 核对一致）——
   确定“哪间屋、哪个预约范围”；
2. **实际隔断到位回报**（`PartitionReport` 流 → `PartitionSiteState`
   推导的 `ZoneDecision`）——确定“当前是 DIVIDED / JOINED / PARTIAL /
   UNKNOWN，以及逐区分代 gen”。

租约把以下要素绑成一个不可拆分的授权单元：

```
租约 = 分区(zone) + 授权屏(screen) + 内容密级(PRIVATE/PUBLIC)
     + 来源分区 + 投屏发布角色(caster) + 节目(program)
     + 分区世代(zone_generation/epoch) + 换屋回单(receipt_id)
     + 签发时刻 + 短有效期(默认 120s)
```

输出端在**每次切屏/发布时都重新采集当前分区并复验整条绑定**；任一事实
不成立，请求被实际封禁并留下 `CastDecision` 轨迹。房间预约只证明“屋
被预约”，不能证明“隔断此刻到位、该屏属于该私密区”——所以移动前要拿
的是这份**与到位事实同生共死的短时租约**；隔断移动过程中位置不确定，
租约根本不签发，私密输出失败关闭。

## 1. 母题参考工作树与第一阶段：修复“不一致的对外房间”

按题面“给母题挂一个参考工作树”，已从母题唯一初始提交
`e99b49a Initial task materials 2469` 挂出独立参考工作树：

```bash
git worktree list
# /workspace                     e99b49a (detached HEAD)  ← 工作区（修复+新增）
# /workspace/.reference/motif   e99b49a (detached HEAD)  ← 母题 pristine 参考树
diff -ru /workspace/.reference/motif/caldesk /workspace/caldesk \
     --exclude=__pycache__
```

先用题面指定的两份核对脚本复现红灯（它们就是“用 room.py 和合法换屋
回单核对不一致的对外房间”的可执行证据）：

```bash
python3 known_issues/room.py     # D3：回单确认换入接待室A，对外却写接待室B
python3 known_issues/rebook.py  # D2：第二次合法改时后，对外仍停在第一次时间
```

根因与“范围证据”修复：

| 缺陷 | 根因 | 修复 |
| --- | --- | --- |
| D3 对外房间与换屋回单不一致 | `Override` 不携带新房间，`InternalArchive.all_occupancy` 永远用主事件 `Series.room`；`Receipt` 也不记录确认房间 | `Override.room`（生效房间）+ `Override.effective_room()`；`Receipt.new_room`；占用与外借 LOCATION 取例外生效房间；iCalendar 例外写出/读回保留 LOCATION（`caldesk/model.py`、`caldesk/booking.py`、`caldesk/ical.py`） |
| D2 最新合法改时不生效 | 同一 `recurrence_id` 追加多条 Override，`Series.override_for` 返回第一条 | `BookingEngine._upsert_override`：同一原实例的新合法回单**替换**旧例外（取消同样覆盖改时）；经办回执 `archive.receipts` 仍逐条 append，合法历史不被覆盖 |
| 核对只在测试里 | 缺少可复用审计 | 新增 `caldesk/evidence.py`：从**真实导出的 ICS 文本**解析 VEVENT，按“每实例最后一份回单”核对 `new_start/new_room`，产出 `ScopeAudit`；`python3 -m caldesk.cli audit` |

修复后：两份 `known_issues` 脚本转绿，原 18 个测试与新增 18 个测试
（合计 **36**）全部通过；`sample_calendars/*.ics` 重新生成后与母题
逐字节一致（既有情节只改时间、未换房，证明修复无回归）。

## 2. 信任分区状态机：只信实际回报

`PartitionSiteState` 持有 append-only 的 `PartitionReport` 流，并按回报
推导 `ZoneDecision`（每次判定都快照给输出端）：

| 回报 | 含义 | 分区推导 |
| --- | --- | --- |
| `FULLY_RETRACTED` | 隔断整机收起 | 两侧相位 OPEN → `JOINED`（单一公共区 `zone-public`） |
| `PARTITION_MOVING` | 隔断运动中 | `transit=True` → `UNKNOWN`（位置不确定，失败关闭） |
| `ZONE_IN_PLACE(zone= north/south)` | 某一侧隔断段实际到位 | 两侧都到位→`DIVIDED`；仅一侧→`PARTIAL`（该侧为可信窄区） |
| `ZONE_OPEN(zone=...)` | 某侧段打开 | 相位回落 |

两个世代量用于陈旧防护：

- `epoch`：全局拓扑标签每次变化递增（JOINED→UNKNOWN→PARTIAL→DIVIDED…）；
- `zone_generations[zone]`：**某区“新到位建立信任”或“到位事实被破坏”
  时推进**。关键细节：`PARTIAL(北已到位) → DIVIDED(南补到位)` 只扩面，
  北室相位不变、其 gen 不推进——北室已确认的受限展示与租约承诺不必
  因另一侧迟报而中断；而 `DIVIDED → FULLY_RETRACTED(JOINED)` 会把
  N/S 的 gen 都 +1，旧租约立刻成为陈旧世代。

物理锚点 `ZoneLayout`：`zone-north ↔ 接待室A ↔ 北室私密屏
screen-north-private`、`zone-south ↔ 接待室B ↔ 南室私密屏
screen-south-private`、`zone-public ↔ 公共区 ↔ 中心共用屏
screen-shared`。图形中的房间、门徽、屏都按这张表绘制。

## 3. 租期如何从“换屋回单 + 到位回报”产生，以及授权何时结束/缩窄

`TrustLeaseAuthority.issue(...)` 签发私密租约前依次要求：

1. 屏确实锚定在请求分区（`Screen.zone_id`）；
2. `ZoneDecision.trusted_private_zones` 包含该分区
   （DIVIDED→N+S；PARTIAL→仅已确认侧；JOINED/UNKNOWN→空）；
3. 投屏角色 `CasterGrant` 在时刻有效，且 `zones/classes` 覆盖
   该分区与 PRIVATE；
4. 若绑定 `scope_uid`，`RoomScopeRegistry` 中该 UID 的**最新**回单
   房间必须等于屏所在房间（租约记录 `scope_receipt_id`）。

`renew()` 用同一套事实重新校验并把 `expires_at` 顺延一个 TTL；扩面导致
全局 epoch 变化但本区分代未变时，重新锚定 epoch；本区分代被破坏则把
租约置 `STALE` 并拒绝续期。

### 较早授权（角色/租约/房间范围）的自然结束与缩窄事实

| 事实 | 授权/租期的命运 | 系统行为与判定码 |
| --- | --- | --- |
| 租约 TTL（120s）走完且未续 | 租约**自然到期** | `BLOCK_LEASE_EXPIRED`，状态 `EXPIRED` |
| `CasterGrant.expires_at` 到达（如预约窗口 08:00–18:00） | 门侧/发布授权**自然到期** | 新请求 `BLOCK_GRANT_EXPIRED`；对账撤回在播画面 |
| 隔断改回/打开，逐区分代推进 | 绑定旧 gen/epoch 的租约**世代失效** | 租约置 `STALE`；重试 `BLOCK_STALE_GENERATION`；`reconcile` 切安全输出 |
| DIVIDED→PARTIAL 或运动/迟报未确认 | 未确认侧的授权范围被事实**缩窄为不可用**；已确认侧保留窄区短约 | 拒发新约 `BLOCK_PARTITION_UNCONFIRMED`；该侧请求封禁；已确认侧可续 |
| 同一预约出现更新的合法换屋回单（引擎以最新回单替换例外，回执留痕） | 旧房间范围证据被**取代/缩窄** | 旧 `scope_receipt_id` 复验失败 `BLOCK_SCOPE_SUPERSEDED` |
| 现场撤下投屏人授权（`revoke_caster`） | 角色**立即终止**（非自然结束，是撤销） | `BLOCK_NO_PUBLISH_ROLE`；在播私密屏立刻切 SAFE；**分区决定保持不变**（变异 M2 验证） |
| 私密内容试图上共用屏 / 跨来源分区 | 不是“授权结束”，而是硬边界 | `BLOCK_PRIVATE_TO_SHARED`（最高优先，先于角色判定）/ `BLOCK_CROSS_ZONE` |

即：**时间到与世代正常推进叫“自然结束”；新的到位/换屋/撤权事实使
既有授权范围变小或消失叫“缩窄/撤销”。** 两种情况输出端都只放行当前
证据支持的画面。

## 4. 独立的投屏隔离控制持有什么、按什么顺序判定

`ScreenIsolationController` 是与预约台/场地状态机独立的组件，它持有：

- **两边目前的本地输入**：`local_inputs["north"/"south"]`
  （输入台、当前素材、采样时刻）；
- **发布角色**：`AuthorizationRegistry`（三个合成角色：`caster-n`
  仅 ZONE_N 的 PRIVATE/PUBLIC、`caster-s` 仅 ZONE_S、`caster-pub`
  仅 ZONE_PUBLIC 的 PUBLIC）；
- **已播的公共资料台账**：`public_ledger`（`BroadcastEntry` 只追加，
  公共演示 `PUB-DEMO-01` 每播一次留一条）；
- 内容目录、三块屏、全部 `CastDecision`、`SafetySwitch`、
  `ProgramCommitment` 与各屏 `ScreenFrame`。

每次 `route(CastRequest)` 的判定链（全部失败关闭、全部留痕）：

1. 屏/素材存在；
2. **硬不变量**：PRIVATE→SHARED 直接 `BLOCK_PRIVATE_TO_SHARED`
   （与角色、分区无关的最高优先级）；
3. 角色存在且未撤/未到期；角色 zone/class 覆盖本次请求
   （否则 `BLOCK_NO_PUBLISH_ROLE` / `BLOCK_GRANT_EXPIRED` /
   `BLOCK_GRANT_SCOPE`）；
4. 客户端切屏采样世代若落后当前区分代 → `BLOCK_STALE_GENERATION`；
5. 私密素材：来源分区必须等于屏分区（`BLOCK_CROSS_ZONE`）；屏分区
   必须在当前可信集合（JOINED→`BLOCK_NO_PRIVATE_ZONE`，其余未确认→
   `BLOCK_PARTITION_UNCONFIRMED`）；
6. 必须有租约且状态/有效期/屏-分区-角色-密级绑定/世代/换屋回单
   全部匹配（`BLOCK_LEASE_MISSING/EXPIRED/REVOKED/BINDING`、
   `BLOCK_STALE_GENERATION`、`BLOCK_SCOPE_SUPERSEDED`）；
7. 全部通过才 `RENDER`，更新屏帧；PUBLIC 不需要私密租约，任何分区
   状态都可上屏，并写入公共台账。

被封禁的请求**不改变当前画面**（`OUTPUT:HOLD`）；只有拓扑/授权对账
`reconcile()` 发现“正在播的私密画面已失去证据”时，才主动把屏切到
`SAFE` 安全画面并记 `SafetySwitch`、释放对应节目承诺。控制器最后用
`verify_invariants()` 自检：无私密获准上共用屏、每次私密 RENDER 都带
有效租约证据与可信分区、台账只含 PUBLIC。四个运行的自检均为零违规。

## 5. 转场与另一侧迟报：选定“已到位区域领短时租约”

题面给了两个合法选项，本实现采用 **方案 A：已经隔到位的区域领短时
显示租约**，并在输出端叠加“每次切屏重采分区”的复验（租约是承诺
载体，重采是每次动作的闸门）。主线合成时钟 2026-12-08：

| 时刻 | 事件 | 分区/租约/输出 |
| --- | --- | --- |
| 09:00:30 | 公共演示 `PUB-DEMO-01` 上中心共用屏 | JOINED；ALLOW，入公共台账（**保留的公共演示**，全程不被后续封禁改动） |
| 09:02:00 | 隔断移动回报 | UNKNOWN；对账（当时无私密在播） |
| 09:02:30–50 | 运动中申北约被拒、无约直投被封、北私密→共用屏被硬封 | 三种码全部实际出现 |
| 09:03:00 | **北室侧到位回报先到**（上一边已确认） | PARTIAL，N gen=1 |
| 09:03:10 | 签发 `L-N001`（120s，绑 N/SCR_N/caster-n/PROG-N-01/回单 R-desk-north-0001） | 租约成立 |
| 09:03:20 | 北室会谈 `PRIV-N-01` 上北室私密屏 | **★ 保留的一条实际获准私密显示**；立 `COMMIT-N-1` 节目承诺 |
| 09:04:00–20 | 南反馈迟来：南约拒发、南直投封、北素材串南屏 `BLOCK_CROSS_ZONE` | 南屏保持 IDLE |
| 09:04:40 / 09:06:00 | `L-N001` 两次续期（每次重采分区/角色/回单） | 承诺连续，有效期跨过 09:07 |
| 09:07:00 | **迟来 4 分钟的南室到位回报到达** | DIVIDED epoch=4；N gen 仍为 1，北画面不中断 |
| 09:07:20–30 | 南约 `L-S002` 签发、南私密显示获准并立承诺 | 南室恢复 |
| 09:07:50 | 北约第 3 次续期，重新锚定扩面 epoch | 成功 |
| 09:08:10 | 北室最终切屏 | ALLOW；终态三屏＝北私密/南私密/公共演示 |

**收到推迟回报时如何切安全输出、如何承诺仍有效节目：**

- 迟报未到期间，未确认侧（南）不签租约、不出现私密画面；任何该侧
  请求都被封，输出端给安全/待机画面；已确认侧（北）凭短约 + 到期前
  续期继续合法展示，`ProgramCommitment` 维持 ACTIVE——这就是对
  “已确认能继续的受限展示”的承诺；
- 若等待期间来了 `MOVING` 或结果不利的回报使分区变 UNKNOWN/缩窄，
  `reconcile()` 立即把失去证据的在播私密屏切 `SAFE`（灰色“安全输出”
  画面），释放承诺；公共屏的公共演示不受影响；
- 迟报最终到达且为到位：分区扩为 DIVIDED，新确认侧走“签发短约→
  首次切屏复验→播出→承诺”的同一流程；已确认侧因逐区分代连续而
  无需中断。

**改回情节**（`run_revert`，产物 `trace_revert.*`）：DIVIDED 下北私密
在播 → 09:02 `MOVING` 切安全 → 09:04 `FULLY_RETRACTED` 改回 JOINED，
N/S gen 1→2、旧约 `STALE` → 09:04:30 带旧采样 gen=1 的自动重试被
`BLOCK_STALE_GENERATION`，带旧租约的重试被 `BLOCK_NO_PRIVATE_ZONE`
封死 → 09:05 公共演示在共用屏继续 → 新私密租约拒签、新请求封禁。
这覆盖“改回后的陈旧请求”。

## 6. 变异验证：只改一类事实，从真实输出看到分区决定

`python3 -m caldesk.cli verify-partition sim_output` 跑四个真实运行并把
**机器可读轨迹与图形落盘**，再由 `tests/test_partition.py` 的
`test_verification_writes_real_artifacts_and_all_checks_pass` 在临时目录
复跑并读回产物断言（不是只看内存）：

- **M1 只改实际隔断到位回报**：主线脚本中把 09:07 南室
  `ZONE_IN_PLACE` 唯一替换为 `PARTITION_MOVING`（输入、角色、素材、
  时刻全部不变，见 `run_main("report_unconfirmed")`）。真实输出
  `trace_main_report_mutation.json` 中终态分区由基线 `DIVIDED` 变为
  `UNKNOWN`；南室 `south_private_live` 步骤消失；南私密请求变为
  `BLOCK_PARTITION_UNCONFIRMED ×4`；北约续期被拒、北终判封禁、北屏
  被安全切换。验证项 5/6 PASS。
- **M2 保持可信分区、仅撤投屏人授权**：报告流与基线完全相同，仅在
  09:06:30 `revoke_caster("caster-n")`
  （`run_main("revoke_north")`）。`verification.json` 显示终态分区仍为
  `DIVIDED`，且被拒的 `REQ-N-FINAL` 决策体里 `zone.topology=DIVIDED`
  ——**分区决定独立地从真实输出可见**；北终判为
  `BLOCK_NO_PUBLISH_ROLE`，`safety_switches` 有一条同码切换，北屏终态
  SAFE；南室私密与公共演示照常。验证项 7/8 PASS。
- 另有授权自然到期测试（`BLOCK_GRANT_EXPIRED` + 到期撤回）与换屋范围
  被新回单取代测试（`BLOCK_SCOPE_SUPERSEDED`）。

`sim_output/verification_report.md` 是 11 项检查的对照表；
`verification.json` 含每个运行的终态分区与判定码计数。当前结果：
**11/11 PASS，四个运行不变量零违规。**

## 7. 合成图形与复现命令

```bash
# 第一阶段：范围证据（D2/D3）
python3 known_issues/room.py
python3 known_issues/rebook.py
python3 -m caldesk.cli audit

# 第二阶段：隔断信任分区模拟 + 图形 + 变异验证（写 sim_output/）
python3 -m caldesk.cli verify-partition sim_output
# 或只跑演示编排（同一验证总装）：
python3 -m caldesk.cli partition-demo sim_output

# 全部测试（36 个）
python3 -m unittest discover -s tests -v
```

产物（`sim_output/`）：

- `partition_storyboard.svg`：8 个关键帧的俯视故事板（合法 XML，
  测试用 ElementTree 解析）；
- `partition_sim.html`：自包含逐步播放器（21 帧 SVG + 右侧判定日志，
  支持按钮/方向键/自动播放；内嵌 JSON 已用 node 做语法校验）；
- `trace_main.txt` / `trace_revert.txt`：终端完整轨迹（回单审计、
  每步分区快照、ALLOW/BLOCK 码与理由、各屏状态、公共台账、安全切换）；
- `trace_main_baseline.json`、`trace_main_report_mutation.json`、
  `trace_main_revoke_mutation.json`、`trace_revert.json`：完整结构化
  真实输出；
- `verification.json` / `verification_report.md`：变异对照与 11 项结论。

图形为纯标准库字符串生成的合成示意图（无真实硬件、无第三方图形库）。
本沙箱仅装 DejaVu 字体、无 CJK 字体，命令行栅格预览里中文不显示；
在有中文字体的浏览器/查看器中打开 SVG/HTML 即正常显示。

## 8. 文件地图

```
caldesk/
  model.py        Override.room（生效房间）、Receipt.new_room、all_occupancy 取生效房
  booking.py      同一原实例最新回单 upsert；改约例外带 target room；回执带 new_room
  ical.py         例外 LOCATION 写出/读回保留换屋房间
  evidence.py     回单↔真实对外 ICS 范围审计（ScopeAudit / audit_world / format_audit）
  partition.py    隔断回报状态机、ZoneDecision/世代、授权、短时租约权威、
                  ScreenIsolationController（输入/角色/公共台账/判定链/对账/不变量）
  simulate.py     证据世界（两份真实换屋回单）、main/revert 情节、M1/M2 变异、
                  run_verification 总装与报告
  graphics.py     SVG 面板/故事板、HTML 播放器、文本轨迹
  cli.py          新增 audit / partition-demo / verify-partition
tests/
  test_scope_evidence.py   D2/D3 回归、审计器抓不一致、房间往返、子进程跑 known_issues
  test_partition.py        封禁矩阵、短约/续期/到期、跨区、改回陈旧、撤权、
                           范围取代、主线保留一私一公、变异与落盘产物核对
known_issues/room.py, rebook.py   题面指定核对脚本（现已通过）
.reference/motif/                 母题 e99b49a 的参考工作树（git worktree）
sim_output/                      本说明第 6/7 节的全部真实产物
```

### 设计边界（与原 caldesk 信息边界一致）

- 隔断模拟的素材全部是合成占位内容（标题明示“合成”），不含真实当事人；
  公共台账只接收 `PUBLIC` 项；
- 新层不把馆内私人标题/客人写进任何对外 ICS；`evidence` 审计的对象仍是
  匿名外借件；
- 所有安全判定为纯函数式同步判定 + 显式时钟（脚本注入 `datetime`），
  不依赖墙钟或网络，因此变异实验可精确复现。
