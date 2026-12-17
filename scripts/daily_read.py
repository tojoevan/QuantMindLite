#!/usr/bin/env python3
"""每日共识回测解读（crontab 用）——盘前/盘后各一次，被约束挡住时静默跳过。

线上调度（服务器时区 UTC，北京时间 = UTC+8，写 crontab 前务必换算）：
    0  1 * * 1-5   北京 09:00 盘前
    30 7 * * 1-5   北京 15:30 盘后

生成逻辑不在这里实现，统一走 rtreview.daily_read_guard —— 与页面手动点击
共用同一套约束（非交易日 / 当日无观点 / 回测底盘不足 / 盘前盘后内容相同 /
同段已存在），杜绝「定时跑出无效解读」和「重复生成」。本脚本只负责：
取参 → 建会话 → 调 guard → 落库 → 心跳/日志。

与手动接口的区别：被 guard 拒绝时是**正常跳过**（exit 0，写日志），不是失败；
只有真正的异常（库打不开、写库失败）才 exit 1 并打 heartbeat fail。

用法：
    daily_read.py pre                        # 北京当日盘前
    daily_read.py post                       # 北京当日盘后
    daily_read.py --date 2026-12-01 pre      # 指定日期补跑（仍受全部约束）
    daily_read.py --db /path/to.db post      # 指定库文件

退出码：0 生成成功或正常跳过 / 1 异常失败 / 2 参数或环境错误。
"""
import os
import sys
import json
import argparse
from datetime import datetime, timedelta, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP_DIR = os.path.dirname(_HERE)          # quant-web 根目录（app.py 所在处）
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

import heartbeat  # noqa: E402 - 依赖上面的 sys.path 注入

DEFAULT_DB = "/opt/quant-web/quantweb.db"


def log(msg: str) -> None:
    ts = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts} 北京] {msg}", flush=True)


def _cn_today() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")


def main() -> int:
    ap = argparse.ArgumentParser(description="每日共识回测解读：盘前/盘后各一份")
    ap.add_argument("session", choices=("pre", "post"), help="pre=盘前 / post=盘后")
    ap.add_argument("--db", default=os.environ.get("QUANTWEB_DB") or DEFAULT_DB,
                    help=f"库文件路径（默认 {DEFAULT_DB}）")
    ap.add_argument("--date", default="", help="北京日期 YYYY-MM-DD，缺省为当日")
    args = ap.parse_args()

    if not os.path.exists(args.db):
        log(f"ERROR 数据库不存在: {args.db}")
        return 2
    date_s = args.date or _cn_today()
    try:
        datetime.strptime(date_s, "%Y-%m-%d")
    except ValueError:
        log(f"ERROR 日期格式不对：{date_s}（应为 YYYY-MM-DD）")
        return 2
    os.environ["QUANTWEB_DB"] = os.path.abspath(args.db)

    # 延迟导入：db.py 建引擎时读 QUANTWEB_DB，必须放在参数解析与环境变量设置之后
    from db import SessionLocal, ConsensusRead
    import rtreview

    label = "盘前" if args.session == "pre" else "盘后"
    db = SessionLocal()
    try:
        ok, reason, content, snap = rtreview.daily_read_guard(db, args.session, date_s)
        if not ok:
            # 约束拒绝 = 正常跳过，不算任务失败
            log(f"跳过 {date_s} {label}：{reason}")
            heartbeat.beat("daily_read_" + args.session, "skip", reason)
            return 0
        row = ConsensusRead(date=date_s, session=args.session, horizon="both",
                            content=content,
                            snapshot_json=json.dumps(snap, ensure_ascii=False))
        db.add(row)
        db.commit()
        db.refresh(row)
        log(f"已生成 {date_s} {label}解读（{len(content)} 字）")
        heartbeat.beat("daily_read_" + args.session, "ok", f"{date_s} {label}已生成")
        return 0
    except Exception as e:
        db.rollback()
        log(f"ERROR 生成 {date_s} {label}失败：{e}")
        heartbeat.beat("daily_read_" + args.session, "fail", str(e))
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
