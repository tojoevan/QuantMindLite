// 04-about-users —— 首页返回 / 关于页 / 管理员设置
// 左上角标题：返回默认落地页（登录 → 圆桌；游客 → 资讯）
function goHome() {
  showView(navDefault());
}
document.getElementById("brand-link").addEventListener("click", goHome);

// ===== 关于：项目框架与设计（右侧页面，非弹窗） =====
function renderAbout() {
  document.getElementById("main").innerHTML = `
    <div class="about-page">
      <h1>关于 · 慢量化</h1>
      <p class="about-sub">项目框架、设计思路与相关内容</p>

      <div id="ops-card"></div>

      <h2>定位</h2>
      <p>面向 A 股的「慢量化」个人操作台：系统基于策略给出操作建议，由你手动执行并回填，再据此继续预测 —— 人机协作、不自动下单。支持多项目并行，从模拟仓位逐步过渡到实仓跟踪。</p>
      <p>产品由四个页面组成：</p>
      <ul>
        <li><b>资讯</b>：订阅抓取的每日资讯流，LLM 自动评分（重要度 1–5 / 推荐理由 / 关联标的），持仓相关优先展示。</li>
        <li><b>圆桌</b>：多个 AI 席位各自给出每日观点，观点保存时自动在论坛建档存档。</li>
        <li><b>交易</b>：持仓跟踪、四策略滚动预测与盈亏回放 —— 闭环的起点。</li>
        <li><b>论坛</b>：观点存档、周期结算帖与每日市场概要；帖子有独立链接，可分享、可回看。</li>
      </ul>

      <h2>技术框架</h2>
      <ul>
        <li><b>前端</b>：原生 HTML/JS + ECharts（CDN），无构建步骤。</li>
        <li><b>后端</b>：FastAPI + SQLite（独立库，不依赖其它服务数据库）。</li>
        <li><b>部署</b>：IPv6 VPS，uvicorn 仅监听 127.0.0.1:8090，systemd 托管，nginx 反向代理对外；静态文件直出，改完即生效。</li>
      </ul>

      <h2>QuantMind 框架</h2>
      <ul>
        <li>设计理念源自开源框架 <b>QuantMind</b>（<a href="https://gitee.com/qusong0627/quantmind" target="_blank" rel="noopener">gitee.com/qusong0627/quantmind</a>，基于微软 Qlib 的 A 股量化预测框架）。</li>
        <li>借鉴其「预测 → 执行 → 反馈」的闭环思想，本项目自建轻量 Web 操作台；当前运行<b>不依赖 QuantMind / Qlib 代码</b>，预测引擎 <code>run_strategy()</code> 为纯函数，默认使用四套可解释的技术指标策略。</li>
        <li>引擎设计上可替换：如需接入 Qlib ML 预测，可新增实现并替换 <code>predictor.run_strategy()</code>；系统保持<b>不自动下单</b>，一切决策由人完成。</li>
      </ul>

      <h2>项目架构设计</h2>
      <ul>
        <li><b>前端（SPA）</b>：登录/游客双入口，资讯 / 圆桌 / 交易 / 论坛四大页面 + 设置；hash 路由（帖子可分享、刷新不丢）；主题持久化。</li>
        <li><b>API 层（FastAPI）</b>：鉴权（pbkdf2 + Bearer 会话）→ 项目 / 行情 / 预测 / 反馈 / 图表 / 资讯 / 圆桌 / 论坛 / 游客接口。</li>
        <li><b>服务层</b>：<code>datasource.py</code> 行情多源回退（腾讯 → 新浪 → akshare → 东方财富）；<code>predictor.py</code> 四策略滚动预测；<code>llm.py</code> 统一 LLM 调用（经 Cloudflare 中继连通多家服务商，含结构化判断）；<code>newsai.py</code> 资讯 AI 评分。</li>
        <li><b>数据层</b>：独立 SQLite，项目 / 行情 / 预测 / 反馈 / 用户 / 会话，多用户按 owner 隔离。</li>
        <li><b>核心闭环</b>：建议 → 反馈 → 再预测；圆桌观点保存自动在论坛建档；多项目并行、限频拉取、游客只读。</li>
      </ul>

      <h2>数据层</h2>
      <ul>
        <li>行情接入多源回退：腾讯 gtimg → 新浪 → akshare → 东方财富，单源限流自动切换。</li>
        <li>仅支持 A 股（含前复权处理）。</li>
      </ul>

      <h2>策略引擎</h2>
      <ul>
        <li>四套可配置策略：<b>动量 momentum</b> / <b>均值回归 meanreversion</b> / <b>通道突破 breakout</b> / <b>基线演示 baseline</b>。</li>
        <li>参数可在「策略设置」面板在线调整并即时重算预测线。</li>
      </ul>

      <h2>预测与图表</h2>
      <ul>
        <li>「滚动预测」对历史每个交易日用截至当日数据计算策略信号，并外推未来 5 个交易日。</li>
        <li>金色虚线 = 策略预测价 + 上下界区间带；蓝线 = 实际行情。</li>
        <li>历史信号标记：红▲买 / 蓝▼卖 / 绿◆HOLD；悬停任意一天可查看各策略当日建议。</li>
      </ul>

      <h2>决策闭环</h2>
      <ul>
        <li>建议 → 你反馈实际买卖 → 系统重新预测；可录入当前持仓（数量/成本），自动回放盈亏。</li>
        <li>圆桌观点（输出为分析结论）另经 LLM 抽取为「标的 + 方向 + 依据」结构化判断，与真实行情机械比对得出 T+1 / T+5 素材质量（观点复盘，= 命中率）——对错由行情判定，不由 LLM 自评。</li>
      </ul>

      <h2>安全</h2>
      <ul>
        <li>已启用多用户登录：用户名为邮箱地址，首个注册用户自动成为管理员。</li>
        <li>普通用户仅能访问自己的项目；管理员额外拥有「设置」页面，可处理用户的“忘记密码”申请并重置为随机密码。</li>
      </ul>

      <p class="about-foot">仅本地/自部署用途 · <a href="https://github.com/tojoevan/QuantMindLite" target="_blank" rel="noopener">GitHub 仓库</a></p>
    </div>`;
  renderOpsStatus();
}

// ===== 运行状态（仅管理员）=====
// 数据来自 GET /api/ops/status（后端 ops.py 计算）。顶栏徽标、关于页卡片、ntfy
// 推送走的是同一份判定，避免「卡片说正常、推送说异常」这种自相矛盾。
// 徽标与卡片共用 60 秒缓存：进出关于页不会重复打请求，两处也不会显示不同状态。
const OPS_LABEL = { ok: "正常", warn: "超期", error: "异常" };
let _opsCache = null, _opsCacheAt = 0, _opsInflight = null;

async function loadOpsStatus(force) {
  if (!force && _opsCache && Date.now() - _opsCacheAt < 60000) return _opsCache;
  const st = await API("GET", "/api/ops/status");
  _opsCache = st; _opsCacheAt = Date.now();
  return st;
}

// 顶栏徽标渲染：颜色 + 文字给结论，title 里列明哪几项不对（不必点进去才知道）。
function applyOpsPill(st) {
  const pill = document.getElementById("ops-pill");
  if (!pill) return;
  const state = (st && st.overall) || "error";
  const dot = pill.querySelector(".ops-dot");
  const txt = pill.querySelector(".ops-pill-txt");
  pill.className = "ops-pill ops-pill-" + state;   // 顺带移除 hidden
  if (dot) dot.className = "ops-dot ops-dot-" + (state === "ok" || state === "warn" ? state : "error");
  if (txt) txt.textContent = OPS_LABEL[state] || "未知";
  const issues = (st && st.issues) || [];
  pill.title = `运行状态：${OPS_LABEL[state] || state} · ${st && st.now ? st.now : ""}`
    + (issues.length ? "\n" + issues.join("\n") : "\n全部定时任务按预期产出")
    + "\n点击进入「关于 → 运行状态」看明细";
}

// 读取失败必须显示出来，不能悄悄隐藏徽标：它的意义就是「坏了要看得见」。
function setOpsPillUnknown(msg) {
  const pill = document.getElementById("ops-pill");
  if (!pill) return;
  pill.className = "ops-pill ops-pill-error";
  const dot = pill.querySelector(".ops-dot");
  if (dot) dot.className = "ops-dot ops-dot-error";
  const txt = pill.querySelector(".ops-pill-txt");
  if (txt) txt.textContent = "未知";
  pill.title = "运行状态读取失败：" + msg + "\n点击进入「关于」查看详情";
}

function hideOpsPill() {
  const pill = document.getElementById("ops-pill");
  if (pill) pill.classList.add("hidden");
}

async function refreshOpsPill() {
  const pill = document.getElementById("ops-pill");
  if (!pill) return;
  // 游客 / 普通用户无权限（接口本身也 403），直接不渲染，别留一个点在那儿
  if (!(token && me && me.is_admin)) { hideOpsPill(); return; }
  // 首屏会连续触发两次（脚本加载 + 登录态落地），合并成一次请求，避免白打
  const req = _opsInflight || (_opsInflight = loadOpsStatus(true));
  try {
    applyOpsPill(await req);
  } catch (e) {
    setOpsPillUnknown(String((e && e.message) || e));
  } finally {
    if (_opsInflight === req) _opsInflight = null;
  }
}

async function renderOpsStatus() {
  const box = document.getElementById("ops-card");
  if (!box) return;
  if (!(me && me.is_admin)) { box.innerHTML = ""; return; }

  box.innerHTML = `<div class="ops-card"><span class="ops-muted">运行状态读取中…</span></div>`;

  let st;
  try {
    st = await loadOpsStatus(false);
  } catch (e) {
    box.innerHTML = `<div class="ops-card">
        <div class="ops-head"><span class="ops-dot ops-dot-error"></span><b>运行状态</b>
          <span class="ops-badge ops-badge-error">读取失败</span></div>
        <p class="ops-muted ops-hint">${escapeHtml(String((e && e.message) || e))}</p>
      </div>`;
    setOpsPillUnknown(String((e && e.message) || e));
    return;
  }
  applyOpsPill(st);   // 卡片与顶栏徽标永远同源同值

  const dotCls = { ok: "ops-dot-ok", warn: "ops-dot-warn", error: "ops-dot-error" };
  const label = OPS_LABEL;
  const rows = (st.checks || []).map(c => `
        <tr class="${c.status === "ok" ? "" : "ops-row-bad"}">
          <td class="ops-c-task"><span class="ops-dot ${dotCls[c.status] || ""}"></span>${escapeHtml(c.label)}</td>
          <td class="ops-muted ops-c-sched">${escapeHtml(c.schedule)}</td>
          <td class="ops-c-latest" data-label="产出">${escapeHtml(c.latest || "—")}</td>
          <td class="ops-c-age ${c.status === "ok" ? "ops-muted" : "ops-bad"}">${escapeHtml(c.source === "heartbeat" ? "执行 " + c.age_text : c.age_text)}</td>
          <td class="ops-muted ops-note ops-c-note">${escapeHtml(c.note || "")}</td>
        </tr>`).join("");
  const m = st.metrics || {};
  box.innerHTML = `<div class="ops-card">
      <div class="ops-head">
        <span class="ops-dot ${dotCls[st.overall] || ""}"></span>
        <b>运行状态</b>
        <span class="ops-badge ops-badge-${st.overall}">${label[st.overall] || st.overall}</span>
        <span class="ops-muted ops-now">${escapeHtml(st.now)}</span>
      </div>
      <table class="ops-table">
        <thead><tr><th>任务</th><th>排期</th><th>最近产出</th><th>时效</th><th>备注</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
      <div class="ops-metrics">
        <span>库 <b>${m.db_mb}</b> MB</span>
        <span>WAL <b>${m.wal_mb}</b> MB</span>
        <span>今日资讯 <b>${m.news_today}</b></span>
        <span>待判复盘 <b>${m.rt_pending}</b></span>
        <span>机器运行 <b>${m.uptime_hours}</b> h</span>
      </div>
      <p class="ops-muted ops-hint">判定口径：超期未到 2 倍为「超期」，超过 2 倍或从未产出为「异常」。阈值已为周末/节假日留宽限。标「执行」的项按任务心跳判定——任务跑过、只是上游没新数据时仍算正常，此时「最近产出」会停在旧日期。</p>
    </div>`;
}

// ===== 定时任务运行热力图（GitHub 贡献格子风） =====
// 数据：GET /api/ops/heatmap（heartbeat 运行历史，beat 时自动追加）。
// 渲染在「圆桌 · 合并版实验」页顶部（2026-12-02 从关于页状态卡移过去），
// 本文件只保留渲染函数与标签映射，供 11-quickround.js 的 qrLoadHeatmap() 调用。
// 行 = 任务，列 = 近 30 天（北京日期）；颜色取当日**最差**状态：绿=正常 / 黄=跳过 /
// 红=失败 / 灰=无记录（含未部署心跳前的日子）。移动端横向滚动。
const OPS_TASK_LABEL = {
  quickround_cron: "盘前共识",
  daily_read_pre: "盘前解读",
  daily_read_post: "盘后解读",
  rt_review: "圆桌复盘",
  news_fetch: "资讯抓取",
};
const OPS_HM_STATE = { ok: "正常", skip: "跳过", fail: "失败" };

function renderOpsHeatmap(hm) {
  if (!hm || !(hm.tasks || []).length) return "";
  const days = hm.days || 30;
  // 北京日期序列：今天往回数 days 天（后端 history 也是北京时间）
  const today = new Date(Date.now() + 8 * 3600 * 1000);
  const dates = [];
  for (let i = days - 1; i >= 0; i--) {
    dates.push(new Date(today.getTime() - i * 86400000).toISOString().slice(0, 10));
  }
  const tasks = hm.tasks.slice().sort((a, b) =>
    (OPS_TASK_LABEL[a] || a).localeCompare(OPS_TASK_LABEL[b] || b, "zh"));
  // 月份标尺（GitHub 风）：按月分段，段宽 = 天数 × (格宽 + 间距)，与下方格列对齐；
  // 宽度用 CSS 变量计算，桌面/移动端断点自动对齐。
  const segs = [];
  dates.forEach(d => {
    const m = d.slice(0, 7);
    if (!segs.length || segs[segs.length - 1].m !== m) segs.push({ m, n: 0 });
    segs[segs.length - 1].n++;
  });
  const monthsRow = segs.map(s =>
    `<span class="ops-hm-month" style="width:calc(${s.n} * (var(--hm-cell) + var(--hm-gap)))">${Number(s.m.slice(5))}月</span>`).join("");
  const rows = tasks.map(t => {
    const grid = (hm.grid || {})[t] || {};
    const cells = dates.map(d => {
      const cell = grid[d];
      const st = cell ? cell.status : "";
      const tip = `${d} · ${OPS_TASK_LABEL[t] || t}\n${cell
        ? (OPS_HM_STATE[st] || st) + (cell.runs > 1 ? ` · 执行 ${cell.runs} 次` : "")
          + (cell.detail ? `\n${cell.detail}` : "")
        : "无记录"}`;
      return `<span class="ops-hm-cell ops-hm-${st || "none"}" title="${escapeHtml(tip)}"></span>`;
    }).join("");
    return `<div class="ops-hm-row"><span class="ops-hm-task">${escapeHtml(OPS_TASK_LABEL[t] || t)}</span><span class="ops-hm-cells">${cells}</span></div>`;
  }).join("");
  const last = dates[dates.length - 1];
  return `<div class="ops-heatmap">
      <div class="ops-hm-months">${monthsRow}</div>
      ${rows}
      <div class="ops-hm-caption">
        <span class="ops-muted">截至 ${last}</span>
        <span class="ops-hm-legend">
          <span class="ops-hm-cell ops-hm-none"></span>无记录
          <span class="ops-hm-cell ops-hm-ok"></span>正常
          <span class="ops-hm-cell ops-hm-skip"></span>跳过
          <span class="ops-hm-cell ops-hm-fail"></span>失败
        </span>
      </div>
    </div>`;
}
// 页级导航（圆桌/论坛/交易/设置/关于）已统一收口到 06-pages.js 的 bindNav()；
// 此处仅保留非页级入口（主题切换 + 顶栏健康度徽标）。
document.getElementById("btn-theme").onclick = toggleTheme;

// 顶栏健康度徽标：点开进「关于」。仅在管理员登录态显示（refreshOpsPill 内判权）。
document.getElementById("ops-pill").onclick = () => { if (me && me.is_admin) showView("about"); };
// 首屏拉一次，之后每 5 分钟自刷新；标签页重新可见时补一次（后台标签的定时器会被浏览器节流）。
refreshOpsPill();
setInterval(refreshOpsPill, 5 * 60 * 1000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshOpsPill(); });

// ===== 管理员：设置（当前含用户管理分区；后续全局配置项作为新分区平级加入）=====
async function renderUsers(flash) {
  if (!(me && me.is_admin)) { showAuth("login"); return; }
  document.getElementById("main").innerHTML = `
    <div class="page">
      <div class="page-head">
        <div><h1>设置</h1><p class="page-sub">用户管理 · 全局配置 · 仅管理员可见</p></div>
      </div>
      <div class="panel">
        <div id="users-content"><span class="muted">加载中…</span></div>
      </div>
    </div>`;
  try {
    const [reqs, users] = await Promise.all([
      API("GET", "/api/auth/admin/reset-requests").catch(() => []),
      API("GET", "/api/auth/admin/users").catch(() => []),
    ]);
    const reqHtml = reqs.length
      ? reqs.map(r => `
        <div class="user-row">
          <div><b>${escapeHtml(r.email)}</b><span class="muted"> · 申请于 ${escapeHtml(r.requested_at || "")}</span></div>
          <button class="btn-mini" data-reset="${r.user_id}">重置并生成密码</button>
        </div>`).join("")
      : `<div class="muted">暂无待处理申请</div>`;
    const userHtml = users.map(u => `
      <div class="user-row">
        <div>
          <b>${escapeHtml(u.email)}</b>
          ${u.is_admin ? '<span class="uc-badge">管理员</span>' : ''}
          ${u.disabled ? '<span class="muted">已禁用</span>' : ''}
        </div>
        <div class="row-actions">
          <button class="btn-mini" data-reset="${u.id}">重置密码</button>
          ${u.id === me.id ? '' : `<button class="btn-mini danger" data-del="${u.id}">删除</button>`}
        </div>
      </div>`).join("");
    document.getElementById("users-content").innerHTML = `
      <h4>用户管理 · 待重置申请</h4>
      <div class="user-list">${reqHtml}</div>
      <h4>用户管理 · 全部用户</h4>
      <div class="user-list">${userHtml}</div>
      <div class="muted" style="margin-top:10px">点击「重置并生成密码」后，系统将该用户密码重置为随机密码并显示在下方，请通过邮件把新密码发送给对应用户。</div>
      <div class="muted" style="margin-top:6px">「删除」会<b>不可恢复</b>地移除该用户及其全部项目、行情、预测与反馈数据，并注销其会话；当前登录账户与唯一管理员不可删除。</div>
      <div id="reset-result" class="reset-result hidden"></div>`;

    if (flash) {
      const box = document.getElementById("reset-result");
      box.classList.remove("hidden");
      box.innerHTML = `已为 <b>${escapeHtml(flash.email)}</b> 重置密码：<code class="pw">${escapeHtml(flash.new_password)}</code>
        <button id="copy-pw" class="btn-mini">复制密码</button>
        <div class="muted">请通过邮件将该密码发送给用户，并告知其尽快登录修改。</div>`;
      const cp = document.getElementById("copy-pw");
      if (cp) cp.onclick = () => navigator.clipboard.writeText(flash.new_password).then(() => showToast("已复制密码")).catch(() => {});
    }

    document.querySelectorAll("[data-reset]").forEach(btn => {
      btn.onclick = async () => {
        const uid = parseInt(btn.getAttribute("data-reset"), 10);
        try {
          const r = await API("POST", "/api/auth/admin/reset-password", { user_id: uid });
          renderUsers(r);  // 刷新：该申请已标记为已处理
        } catch (err) { showToast("重置失败：" + err.message); }
      };
    });

    document.querySelectorAll("[data-del]").forEach(btn => {
      btn.onclick = async () => {
        const uid = parseInt(btn.getAttribute("data-del"), 10);
        const row = btn.closest(".user-row");
        const email = row ? row.querySelector("b")?.textContent : "该用户";
        if (!confirm(`确定删除用户「${email}」吗？\n该操作不可恢复：将一并删除其所有项目、行情、预测与反馈数据，并注销其登录会话。`)) return;
        try {
          const r = await API("DELETE", `/api/auth/admin/users/${uid}`);
          showToast(`已删除用户 ${r.deleted}`);
          renderUsers();  // 刷新列表
        } catch (err) { showToast("删除失败：" + err.message); }
      };
    });
  } catch (err) {
    document.getElementById("users-content").innerHTML = `<div class="muted">加载失败：${escapeHtml(err.message)}</div>`;
  }
}
