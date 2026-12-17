"""资讯工作台 · RSS/Atom 抓取与解析（纯标准库）。

为什么要中继：quant-web 所在 VPS（IPv6-only）只有 IPv6 出站、无 IPv4
路由，而绝大多数资讯源只有 A 记录，直连必然失败。故统一经 Cloudflare 中继
（relay.kapibala.icu，见 ../rss-relay）取回原文。

边界：中继只做「带密钥与白名单的管道」，解析、去重、入库全部在本模块完成。
注意 llm.py 在导入时把 socket.getaddrinfo 强制成 AF_INET6（本机 IPv4 出口不可达），
中继域名有 AAAA，因此不受影响。
"""
import html
import hashlib
import re
import ssl
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from db import NewsFeed, NewsItem, Setting

CN_TZ = timedelta(hours=8)
USER_AGENT = "quant-web-news/1.0 (+https://quant.study3d.com)"

_SSL_CTX = ssl.create_default_context()

RELAY_URL_KEY = "news.relay_url"
RELAY_KEY_KEY = "news.relay_key"


# ---------------- 设置读取 ----------------
def get_setting(db, key: str, default: str = "") -> str:
    row = db.get(Setting, key)
    return (row.value if row and row.value is not None else default)


def put_setting(db, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))


# 跨源去重：同源经不同路由/镜像会得到形态各异的 link（财联社的
# www.cls.cn/detail/{id} 与 api3.cls.cn/share/article/{id}?...），guid（=link）
# 不同导致库内重复。把 link 坍缩成「根域名:最长数字 id」让同源镜像归并到同一键。
# 仅对已知会分叉的源生效（避免误删不同站恰巧同 id 的条目）；其余源返回空、不参与。
_DIGIT_RE = re.compile(r"\d{4,}")
_KNOWN_CROSS = ("cls.cn",)


def canonical_key_of(link: str) -> str:
    """跨源去重用的规范化键。

    返回 "{根域名}:{最长数字id}"（如 cls.cn:2512624），或 "" 表示不适用。
    根域名取 hostname 去掉 www/m/apiN 等前缀；只有 _KNOWN_CROSS 内的源才参与，
    普通源（aihot.news/items/xxx 等无数字 id 或不在名单内）一律返回空，
    退回原有的 (feed_id, guid) 去重，不引入误删风险。
    """
    if not link:
        return ""
    try:
        p = urllib.parse.urlparse(link)
        host = (p.hostname or "").lower().split(":")[0]
        root = re.sub(r"^(www|m|h5|web|api\d*)\.", "", host)
        if root not in _KNOWN_CROSS:
            return ""
        nums = _DIGIT_RE.findall(p.path)
        if not nums:
            return ""
        return f"{root}:{max(nums, key=len)}"
    except Exception:
        return ""


def relay_conf(db) -> dict:
    return {
        "url": (get_setting(db, RELAY_URL_KEY) or "").strip().rstrip("/"),
        "key": (get_setting(db, RELAY_KEY_KEY) or "").strip(),
    }


# ---------------- 网络 ----------------
def http_get(target: str, conf: dict, timeout: int = 20) -> bytes:
    """取回 Feed 原文。

    配置了中继则走中继（本机唯一可行路径）；未配置时直连——仅对确实有 AAAA
    记录的源有效，用于本地开发或个别境外源。
    """
    relay_url = conf.get("url") or ""
    if relay_url:
        full = f"{relay_url}/fetch?url={urllib.parse.quote(target, safe='')}"
        headers = {"User-Agent": USER_AGENT, "x-relay-key": conf.get("key") or ""}
    else:
        full = target
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        }
    req = urllib.request.Request(full, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
        return resp.read()


# ---------------- XML 解析（RSS 2.0 / Atom，纯标准库） ----------------
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


# 各格式的根元素闭合标签。用于下面「文档元素之后有杂质」的容错截断。
_ROOT_CLOSERS = (b"</rss>", b"</feed>", b"</rdf:RDF>", b"</opml>")


def _xml_root(raw: bytes):
    """解析出 XML 根元素，对「文档元素之后还有内容」这一种错误做容错。

    为什么要容错：部分源经过 CDN 后，正文末尾会被追加一段统计脚本。
    实测样本 —— 华尔街见闻 `dedicated.wallstreetcn.com/rss.xml`：
    源站把这份 RSS 的 Content-Type 标成 `text/html`，经 Cloudflare 时触发了
    「HTML 改写」，在 `</rss>` 之后插入了 `beacon.min.js` 的 <script>。
    浏览器容忍，XML 解析器不容忍，`ET.fromstring` 直接抛
    `ParseError: junk after document element` —— 于是源明明有 62 条内容却一条都拿不到。

    只在这一种错法上兜底，其余解析错误原样抛出，不掩盖真正的问题。
    截断依据：根标签只有固定的几种，而追加进来的杂质里不会出现它们，
    所以最后一个 `</rss>` 就是根元素的结束位置。
    """
    try:
        return ET.fromstring(raw)
    except ET.ParseError as e:
        if "junk after document element" not in str(e):
            raise
        for closer in _ROOT_CLOSERS:
            i = raw.rfind(closer)
            if i != -1:
                return ET.fromstring(raw[:i + len(closer)])
        raise


def _first(el, name: str):
    """按「去命名空间后的标签名」找第一个直接子节点（RSS 与 Atom 通用）。"""
    if el is None:
        return None
    for child in el:
        if _local(child.tag) == name:
            return child
    return None


def _first_text(el, *names) -> str:
    for n in names:
        child = _first(el, n)
        if child is not None and child.text:
            return child.text.strip()
    return ""


def _all_text(el, name: str) -> str:
    """取所有同名子节点的文本，逗号拼接（如多个 category）。"""
    if el is None:
        return ""
    out = []
    for child in el:
        if _local(child.tag) == name and child.text and child.text.strip():
            out.append(child.text.strip())
    return ",".join(out)


_BLOCK_RE = re.compile(r"(?is)<\s*(br|/p|/div|/li|/h[1-6]|/tr)\s*/?>")
_TAG_RE = re.compile(r"(?s)<[^>]+>")
# 源站用来引导回站的尾注行：🔗 阅读原文 / via AIHOT · <自身条目链接> / source: …
_DROP_LINE_RE = re.compile(r"^(🔗|via\s|source\s*:|原文链接|查看原文|阅读原文)", re.I)
# 整行只是一条 URL（或「来源名 · URL」），正文里没有这种写法
_PURE_URL_RE = re.compile(r"^(?:https?://\S+|[^·]{1,20}\s*·\s*https?://\S+)\s*$")


def strip_html(s: str) -> str:
    """HTML → 纯文本：保留段落，丢掉源站用来引流的尾部链接行。"""
    if not s:
        return ""
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = _BLOCK_RE.sub("\n", s)
    s = _TAG_RE.sub("", s)
    s = html.unescape(s)
    lines = []
    for ln in s.split("\n"):
        ln = ln.strip()
        if not ln or _DROP_LINE_RE.match(ln) or _PURE_URL_RE.match(ln):
            continue
        lines.append(ln)
    return "\n".join(lines).strip()


def parse_date(s: str):
    """RSS pubDate（RFC822）/ Atom（ISO8601）→ UTC naive datetime。"""
    if not s:
        return None
    s = s.strip()
    try:
        dt = parsedate_to_datetime(s)
        if dt is not None:
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            return dt
    except Exception:
        pass
    try:
        iso = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        return None


_PAREN_RE = re.compile(r"\(([^()]*)\)\s*$")


def source_name_of(author: str, link: str = "") -> str:
    """从 author 里提取原始来源名：'noreply@aihot.news (MIT News)' → 'MIT News'。"""
    author = (author or "").strip()
    if author:
        m = _PAREN_RE.search(author)
        if m and m.group(1).strip():
            return m.group(1).strip()
        return author
    if link:
        try:
            return urllib.parse.urlparse(link).hostname or ""
        except Exception:
            return ""
    return ""


def parse_feed(raw: bytes):
    """解析 RSS 2.0 / Atom，返回 (meta, entries)。条目字段已归一化。"""
    root = _xml_root(raw)
    kind = _local(root.tag)
    entries = []
    meta = {"title": "", "site_url": ""}

    if kind == "rss":
        ch = _first(root, "channel")
        if ch is None:
            raise ValueError("RSS 缺少 channel")
        meta["title"] = _first_text(ch, "title")
        meta["site_url"] = _first_text(ch, "link")
        nodes = [c for c in ch if _local(c.tag) == "item"]
        for it in nodes:
            link = _first_text(it, "link")
            guid = _first_text(it, "guid") or link
            title = _first_text(it, "title")
            raw_desc = _first_text(it, "description", "encoded")
            if not raw_desc:
                ce = _first(it, "content")
                raw_desc = (ce.text or "") if ce is not None else ""
            published = parse_date(_first_text(it, "pubDate", "date", "published", "updated"))
            author = _first_text(it, "author", "creator")
            entries.append(_norm(title, link, guid, raw_desc, published, author,
                                 _all_text(it, "category")))
    elif kind == "feed":  # Atom
        meta["title"] = _first_text(root, "title")
        for ln in root:
            if _local(ln.tag) == "link":
                rel = ln.get("rel") or "alternate"
                if rel == "alternate" and ln.get("href"):
                    meta["site_url"] = ln.get("href")
                    break
        nodes = [c for c in root if _local(c.tag) == "entry"]
        for en in nodes:
            link = ""
            for ln in en:
                if _local(ln.tag) == "link" and (ln.get("rel") or "alternate") == "alternate":
                    link = ln.get("href") or ""
                    break
            if not link:
                for ln in en:
                    if _local(ln.tag) == "link" and ln.get("href"):
                        link = ln.get("href")
                        break
            guid = _first_text(en, "id") or link
            title = _first_text(en, "title")
            raw_desc = _first_text(en, "content", "summary")
            published = parse_date(_first_text(en, "published", "updated"))
            a = _first(en, "author")
            author = _first_text(a, "name") if a is not None else ""
            cats = []
            for c in en:
                if _local(c.tag) == "category" and c.get("term"):
                    cats.append(c.get("term"))
            entries.append(_norm(title, link, guid, raw_desc, published, author, ",".join(cats)))
    else:
        raise ValueError(f"无法识别的 Feed 格式：{kind}")

    # 抽掉解析不到任何内容的条目（有些源会喂占位项）
    entries = [e for e in entries if e["title"] or e["link"]]
    return meta, entries


def parse_opml(raw: bytes):
    """解析 OPML，抽出全部订阅源。

    只认带 `xmlUrl` 的 `<outline>`（OPML 里分组节点没有这个属性，自然被跳过），
    嵌套分组也能取到（用 iter 而非只扫一层）。属性名按规范是 `xmlUrl`，
    但部分生成器写成全小写，两种都接。

    返回 `[{"title": …, "url": …}]`，顺序即文档顺序，已去重。
    """
    root = _xml_root(raw)
    if _local(root.tag).lower() != "opml":
        raise ValueError(f"不是 OPML 文件（根节点是 {_local(root.tag)}）")
    out, seen = [], set()
    for el in root.iter():
        if _local(el.tag).lower() != "outline":
            continue
        url = (el.get("xmlUrl") or el.get("xmlurl") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append({
            "title": (el.get("title") or el.get("text") or "").strip()[:200],
            "url": url[:600],
        })
    return out


def _norm(title, link, guid, raw_desc, published, author, category) -> dict:
    link = (link or "").strip()
    guid = (guid or "").strip()
    if not guid:
        guid = hashlib.md5(
            ((title or "") + (published.isoformat() if published else "")).encode("utf-8")
        ).hexdigest()
    return {
        "title": (title or "").strip(),
        "link": link,
        "guid": guid[:255],
        "summary": strip_html(raw_desc or ""),
        # 2026-11-08 起不再存 content（原始 HTML）：
        # 实测 6635/6635 条 strip_html(content) 与 summary 完全相等，
        # 即它只是同一段话带标签的版本，信息增量为 0，却占了整库约 30MB。
        "published_at": published,
        "author": (author or "").strip()[:200],
        "source_name": source_name_of(author, link)[:200],
        "category": (category or "").strip()[:64],
    }


# ---------------- 入库 ----------------
def feed_urls(feed: NewsFeed) -> list:
    """返回该源的候选 URL 列表（主 URL + 备用 URL）。

    多实例容灾：RSSHub 公共实例可能单个失效，把同内容的不同实例 URL 放在
    backup_urls（逗号分隔），主 URL 抓取失败时依次尝试备用，提高源可用性。
    """
    urls = [feed.url]
    backups = (feed.backup_urls or "").split(",")
    for b in backups:
        b = b.strip()
        if b and b not in urls:
            urls.append(b)
    return urls


def refresh_feed(db, feed: NewsFeed, limit: int = 60, retries: int = None) -> dict:
    """抓取单个源并入库。返回统计；异常不抛出，写进 last_error 后返回。

    retries：失败重试次数。不传则取 feed.retries（库里默认 3，即每个候选
    URL 最多试 4 次）。这是**全源通用**机制：每个订阅源都有独立 retries 字段，
    所有源经中继抓取时都可能出现偶发抖动（大包源如 870KB 的 RSS 更明显），
    单次失败就记 error 太脆弱。故加重试 + 指数退避：首错等 2s、再等 4s、
    再等 8s（封顶 10s），既给抖动中的链路恢复时间，又避免对上游猛打。
    超时也从 30s 放宽到 45s，兜住大包源偶发的慢响应。定时抓取每天跑，
    没必要因一次抖动就把源记成 error。

    多实例容灾（2026-10-19）：主 URL（feed.url）重试耗尽失败后，依次尝试
    feed.backup_urls 中的备用 URL；全部失败才记 error，并把最后一个错误
    写入 last_error（带「重试 N 次仍失败」与「主源失败，备用 N 成功」留痕）。
    """
    if retries is None:
        retries = feed.retries or 1
    conf = relay_conf(db)
    now = datetime.utcnow()
    raw, msg = None, ""
    used_url = feed.url
    urls = feed_urls(feed)
    for idx, url in enumerate(urls):
        for attempt in range(retries + 1):
            try:
                raw = http_get(url, conf, timeout=45)
                used_url = url
                break
            except Exception as e:
                msg = f"{type(e).__name__}: {e}"[:400]
                if attempt < retries:
                    # 指数退避：2s → 4s → 8s … 封顶 10s，给抖动链路恢复时间
                    time.sleep(min(2 * (2 ** attempt), 10))
        if raw is not None:
            break
        # 主 URL 重试耗尽失败，继续尝试备用 URL（每个备用 URL 也带 retries 重试）
        if idx < len(urls) - 1:
            msg = f"{msg}（主源失败，尝试备用 {idx + 1}）"[:400]
    if raw is None:
        feed.last_fetched = now
        feed.last_status = "error"
        # 失败信息带重试次数，便于判断是真死源还是只是抖了一下
        feed.last_error = f"重试 {retries} 次仍失败：{msg}"[:400]
        db.commit()
        return {"feed_id": feed.id, "ok": False, "status": "error", "empty": False,
                "error": feed.last_error, "added": 0, "updated": 0}

    try:
        meta, entries = parse_feed(raw)
    except Exception as e:
        # 抓到了但解析不了（XML 损坏/格式变了）——重试无意义，直接记 error
        msg = f"{type(e).__name__}: {e}"[:400]
        feed.last_fetched = now
        feed.last_status = "error"
        feed.last_error = msg
        db.commit()
        return {"feed_id": feed.id, "ok": False, "error": msg, "added": 0, "updated": 0}

    if not (feed.title or "").strip() and meta.get("title"):
        feed.title = meta["title"][:200]
    if not (feed.site_url or "").strip() and meta.get("site_url"):
        feed.site_url = meta["site_url"][:600]

    # 跨源去重：先算每条的规范化键，批量查库里已存在的键集合（避免逐条查）
    for e in entries[:max(1, limit)]:
        e["_ck"] = canonical_key_of(e["link"])
    cks = {e["_ck"] for e in entries[:max(1, limit)] if e.get("_ck")}
    seen_ck = set()
    if cks:
        seen_ck = {r[0] for r in db.query(NewsItem.canonical_key)
                   .filter(NewsItem.canonical_key.in_(cks)).all()}

    added = updated = 0
    # 批次内 guid 去重（2026-11-18）：session 是 autoflush=False，下面这个
    # `db.query(...).first()` **看不到本轮刚 add、还没 flush 的对象**。所以同一个
    # 源一次抓取里若出现两条相同 guid（同文重复推送 / 镜像条目），第二条照样查不到
    # 已存在，于是又 add 一次，最后 commit 时撞 uq_news_item_feed_guid，
    # 整个 refresh_all 掀翻——历史事故详见 refresh_all 的 except 注释。
    # 这里先按 guid 挡一道，根除本条路径上的唯一约束冲突。
    seen_guid = set()
    for e in entries[:max(1, limit)]:
        g = e["guid"]
        if g in seen_guid:
            continue
        seen_guid.add(g)
        obj = (db.query(NewsItem)
               .filter(NewsItem.feed_id == feed.id, NewsItem.guid == g)
               .first())
        if obj is not None:
            # 源内更新；star / ai_* 属于本地状态，绝不覆盖
            obj.title = e["title"][:500] or obj.title
            obj.link = e["link"][:900] or obj.link
            obj.summary = e["summary"] or obj.summary
            obj.source_name = e["source_name"] or obj.source_name
            obj.category = e["category"] or obj.category
            if e["published_at"]:
                obj.published_at = e["published_at"]
            updated += 1
            continue
        # 源内无重复，但规范化键已存在 → 是另一源的镜像条目，跳过（跨源去重）
        ck = e.get("_ck")
        if ck and ck in seen_ck:
            continue
        db.add(NewsItem(
            feed_id=feed.id, guid=g, title=e["title"][:500], link=e["link"][:900],
            author=e["author"], source_name=e["source_name"], category=e["category"],
            summary=e["summary"], published_at=e["published_at"],
            canonical_key=ck,
        ))
        added += 1
        if ck:
            seen_ck.add(ck)

    feed.last_fetched = now
    if entries:
        feed.last_status = "ok"
        # 多实例容灾：若主 URL 失败、备用 URL 成功，在 last_error 里留痕便于排障
        if used_url != feed.url:
            feed.last_error = f"主源失败，备用 URL 成功（{used_url}）"
        else:
            feed.last_error = ""
    else:
        # 解析成功但一条内容都没有 = **僵尸源**，不能记 ok。
        # 典型样本：新浪财经 RSS（rss.sina.com.cn/*）—— HTTP 200、Content-Type text/xml、
        # 但 channel 里 pubDate 冻结在 2018-09-23 且不含任何 <item>。
        # 只看状态码会以为「抓取成功」，于是白名单、订阅、调度全都配对了却永远没内容。
        feed.last_status = "empty"
        feed.last_error = "源可访问但不含任何条目（疑似已停止更新的僵尸源）"
    db.commit()
    return {"feed_id": feed.id, "ok": bool(entries), "empty": not entries,
            "status": feed.last_status, "error": feed.last_error,
            "added": added, "updated": updated, "parsed": len(entries)}


def refresh_all(db, feed_id=None, limit: int = 60) -> dict:
    q = db.query(NewsFeed)
    if feed_id:
        q = q.filter(NewsFeed.id == feed_id)
    else:
        q = q.filter(NewsFeed.enabled == 1)
    feeds = q.order_by(NewsFeed.sort, NewsFeed.id).all()
    # 先取 (id, 名称) 快照：下面单源失败时会 commit/rollback，ORM 对象随之过期，
    # 事后再读 f.title 会触发重载，反而可能把兜底逻辑本身搞挂。
    targets = [(f.id, (f.title or "")) for f in feeds]
    results = []
    for fid, fname in targets:
        try:
            feed = db.query(NewsFeed).filter(NewsFeed.id == fid).first()
            if feed is None:
                continue
            results.append(refresh_feed(db, feed, limit))
        except Exception as e:              # noqa: BLE001 —— 单源失败不能拖垮整批
            # 2026-11-18 事故：一个源撞 UNIQUE(feed_id,guid) 直接把本函数掀翻，
            # 排在它后面的源（最多 7 个）一个都没跑，当天白天断档 8.5 小时，
            # 而巡检只报「资讯抓取异常」，看不出是「一个源崩了、其余被连坐」。
            # 纪律与 workbench/scripts/monitor.py 的 per-server 容错一致：
            # 回滚该源未提交状态、记 error、继续下一个源。
            db.rollback()
            msg = f"{type(e).__name__}: {e}"[:400]
            try:
                feed = db.query(NewsFeed).filter(NewsFeed.id == fid).first()
                if feed is not None:
                    feed.last_fetched = datetime.utcnow()
                    feed.last_status = "error"
                    feed.last_error = msg
                    db.commit()
            except Exception:               # noqa: BLE001 —— 落状态失败也不能中断整批
                db.rollback()
            print(f"[刷新异常] {fname or fid}: {msg}")
            results.append({"feed_id": fid, "ok": False, "status": "error",
                            "empty": False, "error": msg, "added": 0, "updated": 0})
    return {
        "feeds": len(results),
        "ok": sum(1 for r in results if r.get("ok")),
        "empty": sum(1 for r in results if r.get("empty")),
        "added": sum(r.get("added", 0) for r in results),
        "updated": sum(r.get("updated", 0) for r in results),
        "results": results,
    }


# ---------------- 展示用转换 ----------------
def item_out(it: NewsItem, feed_title: str = "", related: bool = False):
    """转成前端直接可用的形状：日期/时间在服务端算成北京时间，前端不做时区换算。

    related 由调用方（app._news_items_payload）按两条通道算好：
    ① 持仓代码 ∩ ai_codes；② 持仓行业画像关键词命中（newsai.profile_hits，
    覆盖场外基金——新闻不出现基金代码）。本函数只负责带出，不算。
    传入——本模块不碰 Project 表，保持「源数据管道」的职责边界。
    """
    dt = it.published_at
    cn = dt + CN_TZ if dt else None
    return {
        "id": it.id,
        "feed_id": it.feed_id,
        "feed_title": feed_title or "",
        "title": it.title or "",
        "link": it.link or "",
        "source_name": it.source_name or "",
        "category": it.category or "",
        "summary": it.summary or "",
        "date": cn.strftime("%Y-%m-%d") if cn else "",
        "time": cn.strftime("%H:%M") if cn else "",
        "published_at": dt.isoformat() if dt else None,
        "star": 1 if it.star else 0,
        "ai_score": it.ai_score,
        "ai_reason": it.ai_reason or "",
        "ai_tags": it.ai_tags or "",
        "ai_codes": it.ai_codes or "",
        "ai_dup_of": it.ai_dup_of,
        "related": 1 if related else 0,
    }
