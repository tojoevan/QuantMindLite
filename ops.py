"""运行状态巡检（运维视图）。

存在理由：
    本项目有 9 个定时任务全部靠 crontab 驱动，任务之间只用「间隔 20 分钟」
    保证先后，**没有任何环节知道它们到底跑没跑、跑成没跑**。2026-10-22 起
    `rt_review` 的 cron 被删、判定停摆 17 天，是人工翻日志才发现的。
    这里把「每个任务是否产出了新东西」聚合成一份可读状态，供两个消费方：
      1) GET /api/ops/status → 「关于」页的运行状态区（只读展示）
      2) scripts/ops_check.py → 异常时推送到 ntfy（见 scripts/ops_check.py）

设计纪律：
    - **只读**。不写任何业务表，不改任何状态，可以随时调用。
    - 每项检查 = 一个定时任务 → 一个可验证的产出信号。信号优先取业务表
      （能证明「跑成功」），而非日志 mtime（只能证明「跑过」）。
    - 阈值按「任务本该多久产出一次」并留宽限，避免周末、节假日误报。
      因此判定分三档：ok / warn（超期未到 2 倍）/ error（超过 2 倍或从未有数据）。

时间口径：
    DB 里 DateTime 列存的是 naive UTC；`date` 类是北京时间字符串（YYYY-MM-DD）。
    两种混用，故分别用 _hours_since() 与 _days_since() 计算，不能相互比较。
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import func

import heartbeat as hb
from db import (
    MarketPrice,
    NewsDigest,
    NewsItem,
    RtReview,
    RoundtablePost,
    SettleReport,
    engine,
)

BJ = timezone(timedelta(hours=8))
BACKUP_DIR = os.environ.get("QUANTWEB_BACKUP_DIR", "/opt/quant-web-dbbackup")

# 三档判定的权重，用于汇总 overall
_RANK = {"ok": 0, "warn": 1, "error": 2}


def cn_now() -> datetime:
    """北京时间当前时刻（带时区）。"""
    return datetime.now(BJ)


def cn_today() -> str:
    return cn_now().strftime("%Y-%m-%d")


def _utc_now_naive() -> datetime:
    """DB 里 DateTime 是 naive UTC，比较时也必须用同口径。"""
    return datetime.utcnow()


def _hours_since(dt) -> float | None:
    """距离某个 naive-UTC 时刻过了多少小时。None 表示无数据。"""
    if dt is None:
        return None
    return (_utc_now_naive() - dt).total_seconds() / 3600.0


def _days_since(date_s) -> float | None:
    """距离某个北京日期字符串过了多少天（按自然日，不是小时）。"""
    if not date_s:
        return None
    try:
        d = datetime.strptime(str(date_s)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    return float((cn_now().date() - d).days)


def _grade(age_h: float | None, max_h: float) -> str:
    if age_h is None:
        return "error"
    if age_h <= max_h:
        return "ok"
    if age_h <= max_h * 2:
        return "warn"
    return "error"


def _fmt_age(age_h: float | None) -> str:
    if age_h is None:
        return "无数据"
    if age_h < 1:
        return f"{int(age_h * 60)} 分钟前"
    if age_h < 48:
        return f"{age_h:.0f} 小时前"
    return f"{age_h / 24:.1f} 天前"


def _check(key: str, label: str, schedule: str, age_h: float | None,
           max_h: float, latest: str, note: str = "") -> dict:
    """构造一条检查项。age_h 为 None 表示「这个任务从未产出过数据」。"""
    return {
        "key": key,
        "label": label,
        "schedule": schedule,
        "latest": latest,
        "age_hours": None if age_h is None else round(age_h, 1),
        "age_text": _fmt_age(age_h),
        "max_hours": max_h,
        "status": _grade(age_h, max_h),
        "note": note,
    }


# ---------------- 各项检查 ----------------
# 阈值说明（max_h）：
#   资讯类按「每天 2 次」给 30h 宽限；按天产出的给 48h（容一次失败）；
#   涉及行情的给 96h（要跨周末与节假日）；备份给 36h。


def _apply_heartbeat(item: dict, task: str, max_h: float) -> dict:
    """用心跳修正判定，补上「没跑」和「跑了但没事做」的区别。

    产出检查只能证明「有东西产出来」，于是上游没数据时任务明明跑了，
    却和任务挂了一样长红/一样绿。有心跳后：
        心跳新鲜 + 上次成功 → ok（没产出只是无事可做）
        心跳新鲜 + 上次失败 → error（立即可见，不必等阈值）
        心跳超期            → 按心跳年龄判 warn / error（任务没在跑）
    没有心跳文件时原样返回，兼容尚未接入心跳的任务。
    """
    h = hb.read(task)
    age = hb.age_hours(h)
    if age is None:
        return item
    item["age_hours"] = round(age, 1)
    item["age_text"] = _fmt_age(age)
    item["status"] = _grade(age, max_h)
    item["source"] = "heartbeat"
    if h.get("status") == "fail":
        item["status"] = "error"
        item["note"] = "上次执行失败：" + (h.get("detail") or "未记录原因")
    elif h.get("detail"):
        item["note"] = h["detail"]
    return item

def _check_news_fetch(db) -> dict:
    last = db.query(func.max(NewsItem.fetched_at)).scalar()
    item = _check("news_fetch", "资讯抓取", "每日 2 次（12:00 / 20:30）",
                  _hours_since(last), 30,
                  last.strftime("%m-%d %H:%M") if last else "—")
    return _apply_heartbeat(item, "news_fetch", 30)


def _check_news_score(db) -> dict:
    last = db.query(func.max(NewsItem.fetched_at)).filter(
        NewsItem.ai_score.isnot(None)).scalar()
    return _check("news_score", "资讯 AI 评分", "每日 20:50",
                  _hours_since(last), 30,
                  last.strftime("%m-%d %H:%M") if last else "—")


def _check_news_digest(db) -> dict:
    last_date = db.query(func.max(NewsDigest.date)).scalar()
    age_d = _days_since(last_date)
    return _check("news_digest", "市场概要帖", "每日 21:20",
                  None if age_d is None else age_d * 24, 48,
                  last_date or "—")


def _check_settle(db) -> dict:
    last = db.query(func.max(SettleReport.created_at)).filter(
        SettleReport.period == "day").scalar()
    return _check("settle_report", "周期结算", "交易日 22:00",
                  _hours_since(last), 96,
                  last.strftime("%m-%d %H:%M") if last else "—",
                  note="跨周末按 96h 宽限")


def _check_market(db) -> dict:
    last_date = db.query(func.max(MarketPrice.date)).scalar()
    age_d = _days_since(last_date)
    return _check("market_prices", "行情 / 基金净值", "交易日 21:30",
                  None if age_d is None else age_d * 24, 96,
                  last_date or "—",
                  note="QDII 净值有 T+1 延迟")


def _check_roundtable(db) -> dict:
    last_date = db.query(func.max(RoundtablePost.date)).scalar()
    age_d = _days_since(last_date)
    return _check("roundtable", "圆桌观点", "手动 / 每日",
                  None if age_d is None else age_d * 24, 96,
                  last_date or "—")


def _check_rt_review(db) -> dict:
    last_date = db.query(func.max(RtReview.date)).scalar()
    age_d = _days_since(last_date)
    item = _check("rt_review", "观点复盘", "每日 22:10",
                  None if age_d is None else age_d * 24, 96,
                  last_date or "—")
    # 每日任务按 30h 容一次失败；没产出时靠心跳区分「没观点可复盘」与「任务挂了」
    return _apply_heartbeat(item, "rt_review", 30)


def _check_backup() -> dict:
    """备份没有业务表可查，直接看目录里最新的 .db 文件。"""
    newest, newest_path = None, ""
    try:
        for name in os.listdir(BACKUP_DIR):
            if not name.endswith(".db"):
                continue
            p = os.path.join(BACKUP_DIR, name)
            m = os.path.getmtime(p)
            if newest is None or m > newest:
                newest, newest_path = m, name
    except OSError:
        pass
    age_h = None if newest is None else (_utc_now_naive() - datetime.utcfromtimestamp(newest)).total_seconds() / 3600
    latest = datetime.utcfromtimestamp(newest).strftime("%m-%d %H:%M") if newest else "—"
    item = _check("db_backup", "数据库备份", "每日 20:00", age_h, 36, latest,
                  note=newest_path)
    return item


# ---------------- 指标 ----------------
def _db_files() -> tuple[float, float]:
    """返回 (主库 MB, WAL MB)。WAL 在空时可能不存在。"""
    path = engine.url.database or ""
    def _mb(p):
        try:
            return round(os.path.getsize(p) / 1048576.0, 1)
        except OSError:
            return 0.0
    return _mb(path), _mb(path + "-wal")


def _metrics(db) -> dict:
    db_mb, wal_mb = _db_files()

    start_cn = cn_now().replace(hour=0, minute=0, second=0, microsecond=0)
    start_utc = start_cn.astimezone(timezone.utc).replace(tzinfo=None)
    today_news = db.query(func.count(NewsItem.id)).filter(
        NewsItem.fetched_at >= start_utc).scalar() or 0

    pending = db.query(func.count(RtReview.id)).filter(
        (RtReview.verdict_t1 == "pending") | (RtReview.verdict_t5 == "pending")
    ).scalar() or 0

    try:
        with open("/proc/uptime", "r", encoding="ascii") as f:
            uptime_h = float(f.read().split()[0]) / 3600.0
    except (OSError, ValueError, IndexError):
        uptime_h = 0.0

    return {
        "db_mb": db_mb,
        "wal_mb": wal_mb,
        "news_today": today_news,
        "rt_pending": pending,
        "uptime_hours": round(uptime_h, 1),
    }


def status(db) -> dict:
    """汇总所有检查项 + 指标。任何一项 error 则 overall=error，有 warn 则 warn。"""
    checks = [
        _check_news_fetch(db),
        _check_news_score(db),
        _check_news_digest(db),
        _check_settle(db),
        _check_market(db),
        _check_roundtable(db),
        _check_rt_review(db),
        _check_backup(),
    ]
    overall = "ok"
    for c in checks:
        if _RANK[c["status"]] > _RANK[overall]:
            overall = c["status"]

    issues = [f'{c["label"]}：{c["age_text"]}（预期{c["schedule"]}）'
              for c in checks if c["status"] != "ok"]

    return {
        "now": cn_now().strftime("%Y-%m-%d %H:%M"),
        "overall": overall,
        "checks": checks,
        "metrics": _metrics(db),
        "issues": issues,
    }


def summary_text(st: dict) -> str:
    """给推送用的纯文本摘要。"""
    bad = [c for c in st["checks"] if c["status"] != "ok"]
    m = st["metrics"]
    head = f'【慢量化】运行状态 {st["overall"].upper()}  {st["now"]}'
    lines = [head, ""]
    for c in bad:
        lines.append(f'× {c["label"]}：{c["age_text"]}（预期 {c["schedule"]}）')
    if bad:
        lines.append("")
    lines.append(f'库 {m["db_mb"]}MB / WAL {m["wal_mb"]}MB · '
                 f'今日资讯 {m["news_today"]} 条 · 待判复盘 {m["rt_pending"]} 条')
    return "\n".join(lines)
