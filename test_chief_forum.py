# -*- coding: utf-8 -*-
"""_sync_chief_forum 幂等性单测（内存库，不碰线上数据）。

覆盖：
  1. 首次 → 建主题帖 + 首帖，锚点记录 thread_id / updates=1
  2. 内容完全一致 → 不写新层（防反复点保存刷满论坛）
  3. 内容有变 → 追加一层跟帖，带「第 N 次更新」标注
  4. 原帖被删 → 视为首次，重建并改写 thread_id
  5. 一期一轮一帖：同 session 不同 role 各自独立；不同 session 同 role 也独立
  6. 标题含期号与阶段中文名，且不超过 200 字
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import db as dbmod
from db import Base, ChiefSession, ChiefForumLink, ForumThread, ForumPost
import chief

engine = create_engine("sqlite:///:memory:")
Base.metadata.create_all(engine)
db = sessionmaker(bind=engine)()

ok = fail = 0
def check(name, got, exp):
    global ok, fail
    if got == exp:
        ok += 1
        print(f"[PASS] {name}: {got!r}")
    else:
        fail += 1
        print(f"[FAIL] {name}: got {got!r}, expect {exp!r}")

# ---- 造两期会话 ----
s1 = ChiefSession(owner_id=1, title="2026-10-23", status="inspect")
s2 = ChiefSession(owner_id=1, title="2026-10-24", status="inspect")
db.add_all([s1, s2]); db.commit(); db.refresh(s1); db.refresh(s2)

# 1) 首次
tid, added = chief._sync_chief_forum(db, s1, "inspect", "结论A：核心持有。", 1)
db.commit()
check("首次建帖", (added, tid is not None), (True, True))
t = db.get(ForumThread, tid)
check("标题", t.title, "【主事】2026-10-23 第1期 · ① 审视仓位")
check("首帖作者", (t.author_type, t.author_id), ("user", 1))
posts = db.query(ForumPost).filter(ForumPost.thread_id == tid).all()
check("首帖即 1 层", len(posts), 1)
check("首帖内容", posts[0].content, "结论A：核心持有。")
link = db.query(ChiefForumLink).filter_by(session_id=s1.id, role="inspect").one()
check("锚点", (link.thread_id, link.updates), (tid, 1))

# 2) 内容一致 → 不写
tid2, added2 = chief._sync_chief_forum(db, s1, "inspect", "结论A：核心持有。", 1)
db.commit()
check("内容一致不写", (tid2 == tid, added2), (True, False))
from sqlalchemy import func
check("仍 1 层", db.query(func.count(ForumPost.id)).filter(
    ForumPost.thread_id == tid).scalar(), 1)

# 3) 内容有变 → 追加
tid3, added3 = chief._sync_chief_forum(db, s1, "inspect", "结论A改：逐步减持。", 1)
db.commit()
check("同帖追加", (tid3 == tid, added3), (True, True))
posts = (db.query(ForumPost).filter(ForumPost.thread_id == tid)
         .order_by(ForumPost.id).all())
check("现 2 层", len(posts), 2)
check("新层带更新标注", posts[1].content.startswith("（第 2 次更新 · "), True)
check("新层含新内容", "逐步减持" in posts[1].content, True)
check("锚点 updates=2", link.updates, 2)

# 4) 原帖被删 → 重建（与 forum_delete_thread 行为一致：先删跟帖再删主题）
# ⚠️ 不断言 tid 不同：SQLite 会复用刚删掉的最大 id，新帖拿回同一个 id 是正常的
from sqlalchemy import func
db.query(ForumPost).filter(ForumPost.thread_id == tid).delete()
db.delete(t); db.commit()
tid4, added4 = chief._sync_chief_forum(db, s1, "inspect", "结论A改2。", 1)
db.commit()
check("删帖后重建", added4, True)
check("锚点 thread_id 已更新", link.thread_id, tid4)
check("重建后仅首帖", db.query(func.count(ForumPost.id)).filter(
    ForumPost.thread_id == tid4).scalar(), 1)

# 5) 一期一轮一帖：不同 role / 不同 session 互相独立
tidA, _ = chief._sync_chief_forum(db, s1, "ruleinspect", "四件套。", 1)
tidB, _ = chief._sync_chief_forum(db, s1, "draft", "初稿。", 1)
tidC, _ = chief._sync_chief_forum(db, s2, "inspect", "第二期审视。", 1)
db.commit()
check("不同 role 不同帖", len({tidA, tidB}), 2)
check("不同 session 不同帖", tidC not in {tid4, tidA, tidB}, True)

# 6) 标题长度上限（超长 title 截断）
s3 = ChiefSession(owner_id=1, title="T" * 300, status="inspect")
db.add(s3); db.commit(); db.refresh(s3)
tidD, _ = chief._sync_chief_forum(db, s3, "final", "终稿。", 1)
db.commit()
check("标题截断到 200", len(db.get(ForumThread, tidD).title), 200)

# 7) _forum_links_for 只返回有 thread_id 的
links = chief._forum_links_for(s1.id, db)
check("forum_links keys", sorted(links.keys()), ["draft", "inspect", "ruleinspect"])

# 8) _chief_forum_title 各角色中文名
check("role 中文名", [chief._chief_forum_title(s1, r).split("· ")[-1] for r in
                    ("inspect", "ruleinspect", "draft", "review", "final")],
      ["① 审视仓位", "① 纪律审视", "② 初稿", "③ 审查", "④ 终稿"])

print(f"\n{ok} passed, {fail} failed")
raise SystemExit(1 if fail else 0)
