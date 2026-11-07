# -*- coding: utf-8 -*-
"""主事会话的两处高危逻辑回归测试（内存库，不碰线上数据）。

覆盖 2026-11-07 修复的两个真 bug，防止后续改动再次引入：

  A. `_session_or_403` —— 会话归属校验（原为 IDOR：只判存在不判归属，
     任何注册用户遍历 id 就能读到别人的整期记录）
      1. 自己的会话 → 正常返回
      2. 他人会话 → 403
      3. admin 访他人会话 → 仍 403（无豁免）
      4. owner_id 为 None 的公共历史期 → 放行
      5. session_id 为空 → 400
      6. 不存在 → 404

  B. `_prev_session` —— 「上一期」必须是**比本期更早**的那一期
     （原写法 `id != s.id` 倒序第一条取到的是最新一期，导致 #1 的上一期变成 #10，
      继承判断与持仓变更重审判断全部错位）
      1. 中间期的上一期是紧邻的更早期，不是最新期      ← 能抓到旧 bug
      2. 第1期可继承公共历史期（旧实现会返回最新期）    ← 能抓到旧 bug
      3. 最早一期 / 公共期的上一期为 None（行为断言，两版相同，非回归项）
      4. 不同用户的期互不串

关于「能抓到 bug」的判定：已用变异测试逐个核对——把 `_prev_session` 换回
`id != s.id` 的旧写法后，B2/B4 会变红（返回「A-第3期」而非期望值），B1/B3 两版
返回相同、抓不到。保留 B1/B3 是为了锁住正确行为，别把它们当成回归保护。
"""
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from db import Base, ChiefSession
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


def expect_http(fn, code):
    """执行 fn，期望抛出指定状态码的 HTTPException，返回实际状态码（未抛则为 'no-raise'）。"""
    try:
        fn()
    except HTTPException as e:
        return e.status_code
    return "no-raise"


# ---------------- 造数 ----------------
# 插入顺序即 id 顺序，后面靠这个关系断言「更早一期」是否取对
pub = ChiefSession(owner_id=None, title="公共历史期", status="inspect")
db.add(pub); db.commit(); db.refresh(pub)

a1 = ChiefSession(owner_id=1, title="A-第1期", status="inspect")
db.add(a1); db.commit(); db.refresh(a1)

a2 = ChiefSession(owner_id=1, title="A-第2期", status="inspect")
db.add(a2); db.commit(); db.refresh(a2)

a3 = ChiefSession(owner_id=1, title="A-第3期", status="inspect")
db.add(a3); db.commit(); db.refresh(a3)

b1 = ChiefSession(owner_id=2, title="B-第1期", status="inspect")
db.add(b1); db.commit(); db.refresh(b1)

check("造数：id 递增", [pub.id, a1.id, a2.id, a3.id, b1.id] == sorted(
    [pub.id, a1.id, a2.id, a3.id, b1.id]), True)

user1 = SimpleNamespace(id=1, is_admin=False)
user2 = SimpleNamespace(id=2, is_admin=False)
admin = SimpleNamespace(id=99, is_admin=True)

# ---------------- A. _session_or_403 ----------------
print("\n=== A. _session_or_403（会话归属校验）===")
s = chief._session_or_403(a1.id, user1, db)
check("A1 自己的会话可读", s.id, a1.id)
check("A2 他人会话 → 403", expect_http(lambda: chief._session_or_403(a1.id, user2, db), 403), 403)
check("A3 admin 读他人会话 → 仍 403", expect_http(lambda: chief._session_or_403(a1.id, admin, db), 403), 403)
check("A4 公共历史期对所有人放行",
      chief._session_or_403(pub.id, user2, db).id, pub.id)
for label, sid in (("None", None), ("空串", ""), ("0", 0), ("字符串0", "0")):
    check(f"A5 缺 session_id({label}) → 400",
          expect_http(lambda sid=sid: chief._session_or_403(sid, user1, db), 400), 400)
check("A6 不存在的会话 → 404",
      expect_http(lambda: chief._session_or_403(999999, user1, db), 404), 404)

# ---------------- B. _prev_session ----------------
print("\n=== B. _prev_session（上一期必须是更早的一期）===")
# B1/B3 是行为断言：旧实现下结果相同，抓不到 bug，不要当回归项
check("B1 最早一期没有上一期（行为断言）",
      chief._prev_session(pub, db), None)
# B2/B4 是真正的回归项：旧实现（id != s.id）会返回「最新的 A-第3期」
check("B2 第2期的上一期是第1期（旧实现返回第3期）",
      chief._prev_session(a2, db).id, a1.id)
check("B3 第3期的上一期是第2期（行为断言）",
      chief._prev_session(a3, db).id, a2.id)
check("B4 第1期可继承公共历史期（旧实现返回第3期）",
      chief._prev_session(a1, db).id, pub.id)
check("B5 另一用户的期不会串到 A 的期",
      chief._prev_session(b1, db).id, pub.id)
check("B6 上一期严格更早（id 更小）",
      chief._prev_session(a3, db).id < a3.id, True)
check("B7 公共期的上一期不会是别的用户最新一期",
      chief._prev_session(pub, db) is b1, False)

print(f"\n{ok} passed, {fail} failed")
raise SystemExit(1 if fail else 0)
