"""命令行入口：

* ``python -m caldesk.cli cost``                 —— 向用户公开的代价说明
* ``python -m caldesk.cli demo <输出目录>``      —— 跑通题面完整情节并落盘 ICS
* ``python -m caldesk.cli audit``                —— 合法换屋回单↔真实对外房间核对（D2/D3）
* ``python -m caldesk.cli partition-demo [目录]`` —— 隔断信任分区×投屏隔离合成模拟+图形
* ``python -m caldesk.cli verify-partition [目录]`` —— 四类情节与变异验证并写报告
"""

from __future__ import annotations

import sys
from pathlib import Path

from .policy import describe_costs


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv or argv[0] == "cost":
        print(describe_costs())
        return 0
    if argv[0] == "demo":
        out = Path(argv[1]) if len(argv) > 1 else Path("sample_calendars")
        # 延迟导入，避免纯查价时加载整套依赖
        from .scenario import run_scenario
        result = run_scenario(out)
        print(result)
        return 0
    if argv[0] == "audit":
        # 用 known_issues/room.py 的同一 D3 情节核对回单与真实对外房间
        from .evidence import audit_world, format_audit
        from .scenario import build_world
        from .time_utils import local
        world = build_world()
        world.engine.reschedule_instance(
            "north-biweekly", local(2026, 11, 18, 10, 0),
            local(2026, 11, 5, 16, 0), "接待室A")
        audit = audit_world(world)
        print(format_audit(audit))
        return 0 if audit.consistent else 1
    if argv[0] == "partition-demo":
        out = Path(argv[1]) if len(argv) > 1 else Path("sim_output")
        from .simulate import run_verification
        report = run_verification(out)
        print(f"模拟产物已写入 {out}/：")
        for name, info in report["runs"].items():
            print(f"  - {name}: 终态分区={info['zone_final']} "
                  f"判定计数={info['decision_counts']}")
        print(f"验证项 {sum(c['ok'] for c in report['checks'])}/"
              f"{len(report['checks'])} 通过；"
              f"总判定={'全部通过' if report['all_passed'] else '有失败'}")
        print(f"  图形: {out/'partition_storyboard.svg'} / "
              f"{out/'partition_sim.html'}")
        return 0 if report["all_passed"] else 1
    if argv[0] == "verify-partition":
        out = Path(argv[1]) if len(argv) > 1 else Path("sim_output")
        from .simulate import main as sim_main
        return sim_main([str(out)])
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
