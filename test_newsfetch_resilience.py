# -*- coding: utf-8 -*-
"""资讯抓取的容错回归测试（临时库，不碰线上 quantweb.db）。

存在理由（2026-11-18 事故）：一次抓取里某个源撞
`UNIQUE constraint failed: news_items.feed_id, news_items.guid`，而
`refresh_all` 用的是列表推导，异常直接把整批掀翻——排在它后面的源一个都没跑，
当天白天断档 8.5 小时，巡检却只报「资讯抓取异常」，看不出是「一源崩、其余连坐」。

这里锁住三件事：
  1. 同一源一次抓取出现重复 guid 时**不再触发唯一约束**（根因：session 是
     autoflush=False，循环里 `query().first()` 看不到本轮刚 add 的对象）；
  2. 已存在的 (feed_id, guid) 仍走「更新不新增」，不被批内去重误伤；
  3. `refresh_all` 单源抛异常时不中断整批，且该源被记为 error、session 仍可用。
"""
import os
import sys
import tempfile

from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

import newsfetch
from db import Base, NewsFeed, NewsItem

ok = fail = 0


def check(name, got, exp):
    global ok, fail
    if got == exp:
        ok += 1
        print(f"  ok   {name}")
    else:
        fail += 1
        print(f"  FAIL {name}\n       期望 {exp!r}\n       实际 {got!r}")


def new_session():
    """独立的文件型临时库：每例一个，互不影响，也不碰生产库。"""
    path = os.path.join(tempfile.mkdtemp(prefix="nf-test-"), "t.db")
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False)()


def rss(items):
    body = "".join(items)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel><title>Test</title>'
        "<link>https://example.com</link>"
        f"{body}</channel></rss>"
    ).encode("utf-8")


def item(title, link, guid):
    return (f"<item><title>{title}</title><link>{link}</link>"
            f"<guid>{guid}</guid><description>{title} 摘要</description></item>")


def with_http(payload):
    """临时替换 http_get：只测解析入库，不走网络/中继。"""
    saved = newsfetch.http_get

    def fake(target, conf, timeout=20):
        return payload

    newsfetch.http_get = fake
    return saved


def restore_http(saved):
    newsfetch.http_get = saved


def add_feed(db, title, url):
    f = NewsFeed(title=title, url=url, enabled=1)
    db.add(f)
    db.commit()
    return f


# ---------- 1. 批内重复 guid 不得触发唯一约束 ----------
print("\n[1] 同一源一次抓取里的重复 guid")
db = new_session()
feed = add_feed(db, "Dupe", "https://example.com/dupe.xml")
saved = with_http(rss([
    item("A", "https://example.com/a", "g-dup"),
    item("B", "https://example.com/b", "g-dup"),   # 同 guid、不同 link：镜像条目
]))
try:
    r = newsfetch.refresh_feed(db, feed, 60)
finally:
    restore_http(saved)
check("不抛异常且记 ok", r.get("ok"), True)
check("只入库 1 条", db.query(NewsItem).count(), 1)
check("入库的是首条", db.query(NewsItem).first().guid, "g-dup")

# ---------- 2. 已存在条目仍走更新，不被批内去重误伤 ----------
print("\n[2] 已存在 (feed_id, guid) 的二次抓取")
db2 = new_session()
feed2 = add_feed(db2, "Upd", "https://example.com/upd.xml")
db2.add(NewsItem(feed_id=feed2.id, guid="g-same", title="旧标题"))
db2.commit()
saved = with_http(rss([item("新标题", "https://example.com/same", "g-same")]))
try:
    r2 = newsfetch.refresh_feed(db2, feed2, 60)
finally:
    restore_http(saved)
check("仍然只有 1 条", db2.query(NewsItem).count(), 1)
check("旧条目被更新", db2.query(NewsItem).first().title, "新标题")
check("计数为更新而非新增", (r2.get("added"), r2.get("updated")), (0, 1))

# ---------- 3. refresh_all 单源异常不拖垮整批 ----------
print("\n[3] refresh_all 单源抛异常")
db3 = new_session()
f1 = add_feed(db3, "源1", "https://example.com/1.xml")
bad = add_feed(db3, "坏源", "https://example.com/bad.xml")
f3 = add_feed(db3, "源3", "https://example.com/3.xml")
called = []
real_refresh = newsfetch.refresh_feed


def flaky(db_, feed_, limit=60, retries=None):
    called.append(feed_.id)
    if feed_.id == bad.id:
        # 模拟真实故障形态：commit 时撞唯一约束
        raise IntegrityError(
            "UNIQUE constraint failed: news_items.feed_id, news_items.guid",
            None, Exception("uq_news_item_feed_guid"),
        )
    # 顺带验证：坏源异常回滚之后，session 对后续源依然可用
    db_.query(NewsFeed).count()
    return {"feed_id": feed_.id, "ok": True, "added": 1, "updated": 0,
            "empty": False, "status": "ok", "error": ""}


newsfetch.refresh_feed = flaky
try:
    agg = newsfetch.refresh_all(db3, limit=60)
finally:
    newsfetch.refresh_feed = real_refresh

check("三个源都执行了（坏源不中断后续）", sorted(called), sorted([f1.id, bad.id, f3.id]))
check("结果数覆盖全部源", agg["feeds"], 3)
check("坏源记为失败", [r["ok"] for r in agg["results"] if r["feed_id"] == bad.id], [False])
check("坏源错误含唯一约束", "UNIQUE" in (agg["results"][1]["error"] or ""), True)
db3.expire_all()
check("坏源 last_status 落库为 error",
      db3.query(NewsFeed).filter(NewsFeed.id == bad.id).first().last_status, "error")
check("正常源未被牵连为 error",
      db3.query(NewsFeed).filter(NewsFeed.id == f1.id).first().last_status or "", "")

print(f"\n{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
