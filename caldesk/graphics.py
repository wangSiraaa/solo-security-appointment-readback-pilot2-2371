"""合成图形模拟（纯标准库生成 SVG / HTML / 文本轨迹）。

不依赖 PIL/matplotlib/tkinter：每个脚本步骤渲染一张俯视平面图 SVG
（两间屋、可移隔断的实际状态、门侧授权徽标、三块屏的真实输出、租约
芯片与判定码），再组装成：

* ``partition_storyboard.svg`` —— 关键帧故事板（可直接打开/打印）；
* ``partition_sim.html`` —— 自包含逐步播放器（内嵌全部帧 SVG + 判定日志）；
* ``trace_*.txt`` —— 终端可读的真实决策轨迹。

图形只消费 :mod:`caldesk.simulate` 跑出的结果字典，不反向影响判定。
"""

from __future__ import annotations

import html
import json
from pathlib import Path

from .partition import SCREEN_NORTH, SCREEN_SOUTH, SCREEN_SHARED

# 配色（合成示意图）
C_BG = "#f8fafc"
C_ROOM = "#ffffff"
C_ROOM_STROKE = "#334155"
C_PARTITION = "#1e293b"
C_UNCERTAIN = "#d97706"
C_PRIVATE = "#d97706"
C_PUBLIC = "#15803d"
C_SAFE = "#64748b"
C_IDLE = "#e2e8f0"
C_TEXT = "#0f172a"
C_MUTED = "#475569"
C_OK = "#15803d"
C_BLOCK = "#b91c1c"

PANEL_W, PANEL_H = 560, 432
FONT_STACK = ("Noto Sans CJK SC, WenQuanYi Zen Hei, Microsoft YaHei, "
              "PingFang SC, DejaVu Sans, sans-serif")

SCREEN_NAMES = {
    "screen-north-private": "北室私密屏",
    "screen-south-private": "南室私密屏",
    "screen-shared": "中心共用屏",
}
ZONE_ROOM = {"zone-north": "北室 · 接待室A",
             "zone-south": "南室 · 接待室B",
             "zone-public": "公共区"}

TOPO_SHORT = {
    "DIVIDED": "隔断到位 · 两私密区",
    "JOINED": "隔断收起 · 公共区",
    "PARTIAL": "部分到位 · 仅确认侧可信",
    "UNKNOWN": "位置不确定 · 私密串区封禁",
}
TOPO_BAR = {
    "DIVIDED": "分区决定：DIVIDED（两侧隔断到位，N/S 两个私密信任区）",
    "JOINED": "分区决定：JOINED（隔断收起，两间屋连成单一公共区）",
    "PARTIAL": "分区决定：PARTIAL（仅一侧到位，该侧为短时可信窄区）",
    "UNKNOWN": "分区决定：UNKNOWN（运动中/回报未确认，失败关闭）",
}
TOPO_COLOR = {"DIVIDED": C_OK, "JOINED": C_PUBLIC,
              "PARTIAL": C_UNCERTAIN, "UNKNOWN": C_BLOCK}


def xml_escape(text) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _wrap(text: str, max_units: int) -> list[str]:
    """按显示宽度折行：CJK/全角记 2 单位，其余记 1。"""
    lines: list[str] = []
    cur = ""
    width = 0
    for ch in str(text):
        w = 2 if ord(ch) > 0x2E7F else 1
        if width + w > max_units and cur:
            lines.append(cur)
            cur, width = ch, w
        else:
            cur += ch
            width += w
    if cur:
        lines.append(cur)
    return lines[:4]


def _text(x, y, text, size=12, fill=C_TEXT, anchor="start", weight="normal",
          max_units=None, line_height=15, rotate=None):
    rot = f' transform="rotate({rotate} {x} {y})"' if rotate is not None else ""
    head = (f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" '
            f'text-anchor="{anchor}" font-weight="{weight}"{rot} '
            f'font-family="{FONT_STACK}">')
    if max_units is None:
        return head + f'{xml_escape(text)}</text>'
    lines = _wrap(text, max_units)
    out = [head]
    for i, line in enumerate(lines):
        out.append(f'<tspan x="{x}" dy="{0 if i == 0 else line_height}">'
                   f'{xml_escape(line)}</tspan>')
    out.append("</text>")
    return "".join(out)


def _rect(x, y, w, h, fill, stroke="none", sw=1, rx=8, extra=""):
    return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="{sw}" {extra}/>')


def _frame_map(step: dict) -> dict[str, dict]:
    return {f["screen_id"]: f for f in step.get("frames", [])}


def _last_decision(step: dict) -> dict | None:
    decs = step.get("decisions") or []
    return decs[-1] if decs else None


def _partition_svg(zone: dict) -> str:
    """中间可移隔断的状态图形（画布 560x432，墙心 x=280）。"""
    topo = zone.get("topology", "UNKNOWN")
    x = 280
    y0, y1 = 112, 286
    parts: list[str] = []
    if topo == "DIVIDED":
        parts.append(_rect(x - 4, y0, 8, y1 - y0, C_PARTITION, rx=2))
        for yy in range(y0 + 8, y1 - 6, 14):  # 到位 hatch
            parts.append(f'<line x1="{x-4}" y1="{yy+6}" x2="{x+4}" '
                         f'y2="{yy}" stroke="#94a3b8" stroke-width="1.4"/>')
    elif topo == "JOINED":
        parts.append(f'<line x1="{x}" y1="{y0}" x2="{x}" y2="{y1}" '
                     f'stroke="#94a3b8" stroke-width="2" stroke-dasharray="7 6"/>')
        parts.append(f'<path d="M{x-14} {y1-20} h28 M{x-8} {y1-26} l-6 6 '
                     f'l6 6" stroke="{C_MUTED}" stroke-width="2" fill="none"/>')
    elif topo == "PARTIAL":
        half = (y1 - y0) // 2
        parts.append(_rect(x - 4, y0, 8, half, C_PARTITION, rx=2))
        for yy in range(y0 + 8, y0 + half - 6, 14):
            parts.append(f'<line x1="{x-4}" y1="{yy+6}" x2="{x+4}" '
                         f'y2="{yy}" stroke="#94a3b8" stroke-width="1.4"/>')
        parts.append(f'<line x1="{x}" y1="{y0+half}" x2="{x}" y2="{y1}" '
                     f'stroke="{C_UNCERTAIN}" stroke-width="3" '
                     f'stroke-dasharray="6 5"/>')
    else:  # UNKNOWN / 运动中
        parts.append(_rect(x - 5, y0, 10, y1 - y0, "#fef3c7",
                           stroke=C_UNCERTAIN, sw=2, rx=2))
        for yy in range(y0 + 6, y1 - 8, 16):
            parts.append(f'<line x1="{x-5}" y1="{yy+10}" x2="{x+5}" '
                         f'y2="{yy}" stroke="{C_UNCERTAIN}" stroke-width="2"/>')
    # 状态短标签沿墙竖排，避免压到两侧房间/屏
    label = TOPO_SHORT.get(topo, topo)
    color = TOPO_COLOR.get(topo, C_MUTED)
    parts.append(_text(x + 16, (y0 + y1) / 2, label, 11.5, color,
                       anchor="middle", weight="bold", rotate=-90))
    return "".join(parts)


def _screen_private(screen_id, x, y, w, h, frame, revoked=False) -> str:
    name = SCREEN_NAMES.get(screen_id, screen_id)
    mode = (frame or {}).get("mode", "IDLE")
    if mode == "PRIVATE":
        fill, txt = C_PRIVATE, "#ffffff"
    elif mode == "PUBLIC":
        fill, txt = C_PUBLIC, "#ffffff"
    elif mode == "SAFE":
        fill, txt = C_SAFE, "#ffffff"
    else:
        fill, txt = C_IDLE, C_TEXT
    out = [_rect(x, y, w, h, fill, stroke=C_ROOM_STROKE, sw=1.5, rx=10)]
    out.append(_text(x + 12, y + 20, name, 12, txt, weight="bold"))
    if revoked:
        out.append(_text(x + w - 12, y + 20, "授权已撤", 10, "#fecaca",
                         anchor="end", weight="bold"))
    dot = {"PRIVATE": "#fde68a", "PUBLIC": "#bbf7d0",
           "SAFE": "#e2e8f0", "IDLE": "#cbd5e1"}[mode]
    if not revoked:
        out.append(f'<circle cx="{x + w - 14}" cy="{y + 16}" r="4.5" fill="{dot}"/>')
    title = (frame or {}).get("title") or "待机（无投屏请求）"
    title_color = txt if mode != "IDLE" else C_MUTED
    out.append(_text(x + 12, y + 46, title, 13, title_color, weight="bold",
                     max_units=int((w - 24) / 6.8), line_height=16))
    meta_parts = []
    if frame and frame.get("lease_id"):
        meta_parts.append("租约 " + frame["lease_id"])
    if frame and frame.get("caster_id"):
        meta_parts.append(frame["caster_id"])
    meta = " · ".join(meta_parts) if meta_parts else (
        {"PRIVATE": "私密授权屏", "PUBLIC": "公共信号",
         "SAFE": "安全输出", "IDLE": "待机"}[mode])
    out.append(_text(x + 12, y + h - 12, meta, 10, txt,
                      max_units=int((w - 24) / 6.2), line_height=12))
    return "".join(out)


def _screen_shared(frame) -> str:
    """顶部共用屏：紧凑横幅，名称/发布者一行，标题一行（可折两行）。"""
    x, y, w, h = 190, 38, 180, 56
    mode = (frame or {}).get("mode", "IDLE")
    if mode == "PUBLIC":
        fill, txt = C_PUBLIC, "#ffffff"
    elif mode == "PRIVATE":  # 理论上不会出现（硬禁），仍着色警示
        fill, txt = C_BLOCK, "#ffffff"
    elif mode == "SAFE":
        fill, txt = C_SAFE, "#ffffff"
    else:
        fill, txt = C_IDLE, C_TEXT
    out = [_rect(x, y, w, h, fill, stroke=C_ROOM_STROKE, sw=1.5, rx=12)]
    out.append(_text(x + 12, y + 19, "中心共用屏", 11, txt, weight="bold"))
    caster = (frame or {}).get("caster_id")
    if caster:
        out.append(_text(x + w - 12, y + 19, caster, 9.5, txt, anchor="end"))
    title = (frame or {}).get("title") or "共用屏待机（仅公共资料）"
    out.append(_text(x + 12, y + 40, title, 12, txt, weight="bold",
                     max_units=int((w - 24) / 6.4), line_height=13))
    return "".join(out)


def render_panel_svg(step: dict, index: int = 0) -> str:
    """把一个步骤渲染成完整独立 SVG（viewBox 0 0 560 432）。"""
    zone = step.get("zone", {})
    frames = _frame_map(step)
    last = _last_decision(step)
    revoked_n = step.get("key") == "revoke_north_caster" or (
        last is not None and last.get("reason_code") == "BLOCK_NO_PUBLISH_ROLE"
        and last.get("screen_id") == SCREEN_NORTH)

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {PANEL_W} {PANEL_H}" '
             f'width="100%" height="100%" font-family="{FONT_STACK}">',
             _rect(0, 0, PANEL_W, PANEL_H, C_BG, rx=0)]
    # 页眉
    parts.append(_text(16, 26, f"帧 {index + 1:02d} · {step.get('at', '')[11:19]}",
                       13, C_TEXT, weight="bold"))
    parts.append(_text(PANEL_W - 16, 26,
                       f"epoch={zone.get('epoch', '?')} "
                       f"gen={zone.get('zone_generations', {})}",
                       10.5, C_MUTED, anchor="end"))
    # 共用屏（顶部居中横幅）
    parts.append(_screen_shared(frames.get(SCREEN_SHARED)))
    # 两间屋
    parts.append(_rect(20, 104, 220, 190, C_ROOM, C_ROOM_STROKE, 2, rx=14))
    parts.append(_rect(320, 104, 220, 190, C_ROOM, C_ROOM_STROKE, 2, rx=14))
    parts.append(_text(34, 126, ZONE_ROOM["zone-north"], 12.5,
                       C_ROOM_STROKE, weight="bold"))
    parts.append(_text(334, 126, ZONE_ROOM["zone-south"], 12.5,
                       C_ROOM_STROKE, weight="bold"))
    # 门侧授权徽标（靠隔断的内下角）
    n_trusted = "zone-north" in zone.get("trusted_private_zones", [])
    s_trusted = "zone-south" in zone.get("trusted_private_zones", [])
    # 北室门：圆徽在 (218,262)，标签在其左侧右对齐
    n_color = C_BLOCK if revoked_n else (C_OK if n_trusted else "#94a3b8")
    parts.append(f'<circle cx="218" cy="262" r="9" fill="{n_color}"/>')
    parts.append(_text(218, 266, "门", 10, "#ffffff", anchor="middle",
                       weight="bold"))
    n_label = "门侧授权·" + ("已撤" if revoked_n else
                            ("有效" if n_trusted else "未确认"))
    parts.append(_text(206, 266, n_label, 9.5, n_color, anchor="end"))
    # 南室门：圆徽在 (342,262)，标签在其右侧左对齐
    s_color = C_OK if s_trusted else "#94a3b8"
    parts.append(f'<circle cx="342" cy="262" r="9" fill="{s_color}"/>')
    parts.append(_text(342, 266, "门", 10, "#ffffff", anchor="middle",
                       weight="bold"))
    parts.append(_text(354, 266,
                       "门侧授权·" + ("有效" if s_trusted else "未确认"),
                       9.5, s_color, anchor="start"))
    # 隔断
    parts.append(_partition_svg(zone))
    # 两块房间私密屏
    parts.append(_screen_private(SCREEN_NORTH, 36, 140, 188, 100,
                                 frames.get(SCREEN_NORTH), revoked=revoked_n))
    parts.append(_screen_private(SCREEN_SOUTH, 336, 140, 188, 100,
                                 frames.get(SCREEN_SOUTH)))
    # 分区状态条
    topo = zone.get("topology", "UNKNOWN")
    parts.append(_rect(20, 306, PANEL_W - 40, 26, TOPO_COLOR.get(topo, C_MUTED),
                        rx=7))
    parts.append(_text(PANEL_W / 2, 324, TOPO_BAR.get(topo, topo), 12,
                       "#ffffff", anchor="middle", weight="bold",
                       max_units=86))
    # 情节说明
    parts.append(_text(16, 352, f"[{step.get('key', '')}] {step.get('label', '')}",
                       11.5, C_TEXT, weight="bold", max_units=92,
                       line_height=15))
    # 判定码胶囊
    if last is not None:
        ok = last.get("allowed")
        ticker = ("ALLOW " if ok else "BLOCK ") + last.get("reason_code", "")
        color = C_OK if ok else C_BLOCK
    elif step.get("outcome") and isinstance(step["outcome"], dict) \
            and "reason_code" in step["outcome"]:
        oc = step["outcome"]
        ok = oc.get("ok", oc.get("allowed"))
        ticker = ("OK " if ok else "DENY ") + oc.get("reason_code", "")
        color = C_OK if ok else C_BLOCK
    elif step.get("outcome") and isinstance(step["outcome"], dict) \
            and step["outcome"].get("safety_switches"):
        sw0 = step["outcome"]["safety_switches"][0]
        ticker = "SAFE " + sw0.get("reason_code", "")
        color = C_BLOCK
    else:
        ticker = step.get("kind", "")
        color = C_MUTED
    parts.append(_rect(330, 396, 214, 26, "#ffffff", stroke=color, sw=1.5, rx=13))
    parts.append(_text(437, 413, ticker, 10.5, color, anchor="middle",
                       weight="bold", max_units=32))
    parts.append("</svg>")
    return "".join(parts)


KEY_FRAME_ORDER = [
    "public_demo", "move_start", "north_in_place", "north_private_live",
    "south_report", "south_private_live", "north_final_switch",
    "invariant_check",
]


def select_key_steps(result: dict, max_frames: int = 8) -> list[dict]:
    steps = result.get("steps", [])
    by_key = {s["key"]: s for s in steps}
    chosen = [by_key[k] for k in KEY_FRAME_ORDER if k in by_key]
    if len(chosen) < max_frames:
        for s in steps:
            if s not in chosen:
                chosen.append(s)
            if len(chosen) >= max_frames:
                break
    return chosen[:max_frames]


def write_storyboard_svg(result: dict, out_path: str | Path,
                         title: str = "可移隔断信任分区 × 投屏隔离 · 合成图形故事板") -> Path:
    frames = select_key_steps(result)
    cols = 2
    gap_x, gap_y = 24, 28
    header_h = 64
    rows = (len(frames) + cols - 1) // cols
    width = cols * PANEL_W + (cols + 1) * gap_x
    height = header_h + gap_y + rows * (PANEL_H + gap_y) + gap_y
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
           f'height="{height}" viewBox="0 0 {width} {height}" '
           f'font-family="{FONT_STACK}">',
           _rect(0, 0, width, height, "#eef2f7", rx=0),
           _text(gap_x, 34, title, 22, C_TEXT, weight="bold"),
           _text(gap_x, 56,
                 "实际位置（隔断回报）· 门侧授权 · 投屏区三者一致；"
                 "不确定时私密内容绝不进共用屏", 13, C_MUTED)]
    for i, step in enumerate(frames):
        r, c = divmod(i, cols)
        x = gap_x + c * (PANEL_W + gap_x)
        y = header_h + gap_y + r * (PANEL_H + gap_y)
        panel = render_panel_svg(step, i)
        # 把独立 svg 的内容（去掉外壳）嵌进定位 <g>
        inner = panel[panel.index(">") + 1:panel.rfind("</svg>")]
        out.append(f'<g transform="translate({x},{y})">{inner}</g>')
    out.append("</svg>")
    path = Path(out_path)
    path.write_text("".join(out), encoding="utf-8")
    return path


def write_html_player(result: dict, out_path: str | Path,
                      title: str = "隔断信任分区 × 投屏隔离 · 逐步合成模拟") -> Path:
    steps = result.get("steps", [])
    panels = [render_panel_svg(s, i) for i, s in enumerate(steps)]
    payload = [{"key": s["key"], "at": s["at"], "label": s["label"],
                "kind": s["kind"], "svg": p}
               for s, p in zip(steps, panels)]
    data_json = json.dumps(payload, ensure_ascii=False)
    log_rows = []
    for s in steps:
        codes = []
        for d in s.get("decisions", []):
            codes.append(f"{d['action']}:{d['reason_code']}")
        oc = s.get("outcome")
        if isinstance(oc, dict) and "reason_code" in oc and not codes:
            codes.append(("OK:" if oc.get("ok", oc.get("allowed")) else "DENY:")
                         + oc.get("reason_code", ""))
        log_rows.append(
            f"<tr><td>{html.escape(s['at'][11:19])}</td>"
            f"<td>{html.escape(s['key'])}</td>"
            f"<td>{html.escape(s['label'])}</td>"
            f"<td class='codes'>{html.escape('；'.join(codes) or s['kind'])}</td></tr>")
    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
  body {{ margin:0; background:#0b1220; color:#e2e8f0;
         font-family:{FONT_STACK}; }}
  header {{ padding:18px 24px 8px; }}
  h1 {{ font-size:20px; margin:0 0 6px; }}
  .sub {{ color:#94a3b8; font-size:13px; line-height:1.6; }}
  code {{ background:#1e293b; padding:1px 5px; border-radius:4px; }}
  .layout {{ display:flex; gap:18px; padding:12px 24px 24px; flex-wrap:wrap; }}
  .stage {{ flex:1 1 640px; min-width:320px; background:#f8fafc; border-radius:14px;
            padding:8px; box-shadow:0 10px 30px rgba(0,0,0,.35); }}
  .stage svg {{ display:block; width:100%; height:auto; border-radius:10px; }}
  .controls {{ display:flex; align-items:center; gap:10px; margin:10px 4px; color:#0f172a; }}
  button {{ border:0; border-radius:8px; padding:8px 16px; font-size:14px;
            background:#1e293b; color:#fff; cursor:pointer; }}
  button:disabled {{ opacity:.4; cursor:default; }}
  #pos {{ font-variant-numeric:tabular-nums; font-size:13px; min-width:96px; }}
  .log {{ flex:1 1 380px; min-width:300px; max-height:78vh; overflow:auto;
          background:#111c30; border:1px solid #24344d; border-radius:12px; }}
  table {{ border-collapse:collapse; width:100%; font-size:12.5px; }}
  th,td {{ text-align:left; padding:7px 10px; border-bottom:1px solid #1e2c44;
           vertical-align:top; }}
  th {{ position:sticky; top:0; background:#16233b; color:#cbd5e1; }}
  .codes {{ font-family:ui-monospace,Menlo,monospace; color:#fca5a5; white-space:normal; }}
  .stepmeta {{ color:#0f172a; font-size:13px; margin:2px 6px 8px; min-height:20px; }}
</style>
</head>
<body>
<header>
  <h1>{html.escape(title)}</h1>
  <div class="sub">合成图形（无真实硬件）：实际隔断到位回报 → 信任分区世代 → 门侧/投屏授权 →
  短时显示租约 → 三块屏的真实输出。所有判定来自 <code>caldesk.partition</code> 与
  <code>caldesk.simulate</code> 的真实运行；也可用 <code>python3 -m caldesk.cli verify-partition</code> 重新生成。</div>
</header>
<div class="layout">
  <div class="stage">
    <div id="panel"></div>
    <div class="stepmeta" id="meta"></div>
    <div class="controls">
      <button id="prev">← 上一帧</button>
      <button id="play">▶ 自动播放</button>
      <button id="next">下一帧 →</button>
      <span id="pos"></span>
    </div>
  </div>
  <div class="log">
    <table>
      <thead><tr><th>时刻</th><th>步骤</th><th>情节</th><th>判定码</th></tr></thead>
      <tbody>{''.join(log_rows)}</tbody>
    </table>
  </div>
</div>
<script type="application/json" id="steps-data">{data_json}</script>
<script>
const STEPS = JSON.parse(document.getElementById('steps-data').textContent);
let i = 0, timer = null;
const panel = document.getElementById('panel');
const meta = document.getElementById('meta');
const pos = document.getElementById('pos');
const prev = document.getElementById('prev'), next = document.getElementById('next');
function render() {{
  const s = STEPS[i];
  panel.innerHTML = s.svg;
  meta.textContent = `[${{s.key}}] ${{s.at.replace('T',' ').slice(0,19)}}  ${{s.label}}`;
  pos.textContent = `帧 ${{i+1}} / ${{STEPS.length}}`;
  prev.disabled = i === 0;
  next.disabled = i === STEPS.length - 1;
}}
prev.onclick = () => {{ i = Math.max(0, i-1); render(); }};
next.onclick = () => {{ i = Math.min(STEPS.length-1, i+1); render(); }};
document.getElementById('play').onclick = function() {{
  if (timer) {{ clearInterval(timer); timer = null; this.textContent = '▶ 自动播放'; }}
  else {{
    this.textContent = '⏸ 暂停';
    timer = setInterval(() => {{ i = (i+1) % STEPS.length; render(); }}, 1600);
  }}
}};
document.addEventListener('keydown', e => {{
  if (e.key === 'ArrowLeft') prev.click();
  if (e.key === 'ArrowRight') next.click();
}});
render();
</script>
</body>
</html>
"""
    path = Path(out_path)
    path.write_text(doc, encoding="utf-8")
    return path


def write_text_trace(result: dict, out_path: str | Path,
                    title: str | None = None) -> Path:
    lines: list[str] = []
    lines.append("=" * 78)
    lines.append(title or f"合成模拟轨迹：{result.get('scenario')} "
                         f"mutation={result.get('mutation')}")
    lines.append("=" * 78)
    audit = result.get("evidence_audit", {})
    lines.append("")
    lines.append("【范围证据】合法换屋回单 → 真实对外 ICS："
                  + ("全部一致" if audit.get("consistent") else "存在不一致"))
    for c in audit.get("checks", []):
        lines.append(
            f"  [{'PASS' if c['ok'] else 'FAIL'}] {c['receipt_id']} "
            f"{c['uid']} -> {c.get('expected_room')} @ "
            f"{(c.get('expected_start') or '')[11:16]} "
            f"对外={c.get('observed_room')}（{c['matched_by']}）")
    lines.append("")
    lines.append("【时间线】")
    for s in result.get("steps", []):
        z = s["zone"]
        lines.append("")
        lines.append(f"-- {s['at'][11:19]} [{s['key']}] {s['label']}")
        lines.append(f"   分区: {z['topology']} epoch={z['epoch']} "
                     f"gen={z['zone_generations']} trusted="
                     f"{z['trusted_private_zones']}")
        if s.get("detail"):
            lines.append(f"   说明: {s['detail']}")
        for d in s.get("decisions", []):
            mark = "ALLOW " if d["allowed"] else "BLOCK "
            lines.append(
                f"   {mark} {d['request_id']} -> {d['screen_id']} "
                f"{d['material_id']} [{d['classification']}] "
                f"code={d['reason_code']} lease={d.get('lease_id')}")
            lines.append(f"          {d['reason']}")
        oc = s.get("outcome")
        if isinstance(oc, dict) and "reason_code" in oc and not s.get("decisions"):
            mark = "OK   " if oc.get("ok", oc.get("allowed")) else "DENY "
            lines.append(f"   {mark} {oc.get('reason_code')}: {oc.get('detail','')}")
        for f in s.get("frames", []):
            lines.append(
                f"   屏态 {f['screen_id']:24s} {f['mode']:7s} "
                f"{(f.get('title') or '')[:34]} lease={f.get('lease_id') or '-'}")
    lines.append("")
    lines.append("【公共台账（已播公共资料，只追加）】")
    for e in result.get("trace", {}).get("public_ledger", []):
        lines.append(f"  {e['entry_id']} {e['at'][11:19]} {e['screen_id']} "
                     f"{e['material_id']}《{e['title']}》 by {e['caster_id']}")
    lines.append("")
    lines.append("【安全切换】")
    for sw in result.get("trace", {}).get("safety_switches", []):
        lines.append(f"  {sw['at'][11:19]} {sw['screen_id']} "
                     f"{sw['reason_code']}: {sw['reason']}")
    lines.append("")
    errors = result.get("invariant_errors", [])
    lines.append("【不变量自检】" + ("零违规 ✓" if not errors else f"违规: {errors}"))
    path = Path(out_path)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
