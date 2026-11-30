// 11-quickround —— 合并版圆桌实验页：一次 LLM 调用产出全部席位短评。
// 数据存 quickround_runs，不写 roundtable_posts，旧圆桌页与复盘链路零改动。

function qrToday() {
  const d = new Date(Date.now() + 8 * 3600 * 1000);
  return d.toISOString().slice(0, 10);
}

async function renderQuickRound() {
  const main = document.getElementById("main");
  main.innerHTML = `
    <div id="quickround-view" class="qr-view">
      <div class="panel">
        <h3>圆桌 · 合并版实验</h3>
        <div class="qr-bar">
          <label>日期 <input type="date" id="qr-date" value="${qrToday()}"></label>
          <button class="btn-mini" id="qr-run" type="button">一次调用生成</button>
          <button class="btn-mini" id="qr-adopt" type="button">采纳到原圆桌</button>
          <span class="muted" id="qr-meta"></span>
        </div>
        <p class="muted">一次提示词带上全部席位设定与同一份简报，后端只调用一次 LLM。结果存独立表；点「采纳到原圆桌」才写入正式观点与复盘，否则原页面完全不受影响。</p>
        <div id="qr-error" class="qr-error hidden"></div>
      </div>
      <div class="qr-grid">
        <div class="panel"><h3>合并版 · 一次调用</h3><div id="qr-merged" class="muted">加载中…</div></div>
        <div class="panel"><h3>原版 · 席位原文</h3><div id="qr-original" class="muted">加载中…</div></div>
      </div>
      <div class="panel" id="qr-bt-panel">
        <h3>共识回测 <span class="muted">净方向分 vs 实际市场收益 · 全部观点日（含手工/合并版）</span>
          <select id="qr-bt-horizon" class="rt-date-sel" title="判定窗口">
            <option value="t1">T+1</option><option value="t5">T+5</option>
          </select>
        </h3>
        <div id="qr-bt-body"><span class="muted">加载中…</span></div>
      </div>
      <div class="panel" id="qr-read-panel">
        <h3>数据解读 <span class="muted">盘前 / 盘后各一份 · 每份含 T+1 与 T+5 双窗口</span>
          <select id="qr-read-key" class="rt-date-sel" title="选择日期与时段"></select>
          <button class="btn-mini" id="qr-read-pre" type="button">生成盘前</button>
          <button class="btn-mini" id="qr-read-post" type="button">生成盘后</button>
        </h3>
        <div id="qr-read-body"><span class="muted">加载中…</span></div>
      </div>
      <div class="panel" id="qr-trade-panel">
        <h3>调仓记录 <span class="muted">点选动作即记，净分与 T+1 收益自动带</span></h3>
        <div class="qr-trade-bar">
          <select id="qr-trade-code" class="rt-date-sel" title="标的"></select>
          <button class="qr-act" data-act="跟" type="button">跟</button>
          <button class="qr-act" data-act="不跟" type="button">不跟</button>
          <button class="qr-act" data-act="无关" type="button">无关</button>
          <input type="text" id="qr-trade-reason" placeholder="理由（一句话，可留空）" maxlength="300">
          <button class="btn-mini" id="qr-trade-add" type="button">记一笔</button>
        </div>
        <div id="qr-trade-list" class="qr-trade-list"><span class="muted">加载中…</span></div>
      </div>
    </div>`;
  document.getElementById("qr-date").onchange = () => qrLoad();
  const run = document.getElementById("qr-run");
  run.classList.toggle("hidden", !(me && me.is_admin));
  run.onclick = qrGenerate;
  const adopt = document.getElementById("qr-adopt");
  adopt.classList.toggle("hidden", !(me && me.is_admin));
  adopt.onclick = qrAdopt;
  document.getElementById("qr-bt-horizon").onchange = () => qrLoadBacktest();
  const isAdmin = !!(me && me.is_admin);
  const pre = document.getElementById("qr-read-pre");
  const post = document.getElementById("qr-read-post");
  pre.classList.toggle("hidden", !isAdmin);
  post.classList.toggle("hidden", !isAdmin);
  pre.onclick = () => qrGenerateRead("pre");
  post.onclick = () => qrGenerateRead("post");
  document.querySelectorAll("#qr-trade-panel .qr-act").forEach(b => {
    b.onclick = () => {
      document.querySelectorAll("#qr-trade-panel .qr-act").forEach(x => x.classList.remove("on"));
      b.classList.add("on");
    };
  });
  document.getElementById("qr-trade-add").onclick = qrTradeAdd;
  await qrLoad();
  await qrLoadBacktest();
  await qrLoadReads();
  await qrLoadTrades();
}

async function qrLoad() {
  const date = document.getElementById("qr-date").value;
  try {
    qrData = await API("GET", "/api/quickround?date=" + encodeURIComponent(date));
    qrPaint();
  } catch (e) {
    document.getElementById("qr-merged").textContent = "加载失败：" + e.message;
    document.getElementById("qr-original").textContent = "—";
  }
}

function qrPaint() {
  if (!qrData) return;
  const run = qrData.run;
  const meta = document.getElementById("qr-meta");
  const err = document.getElementById("qr-error");
  const adoptBtn = document.getElementById("qr-adopt");
  if (run) {
    const base = `${run.provider || "—"} / ${run.model || "—"} · ${run.prompt_tokens + run.completion_tokens} tokens · ${(run.duration_ms / 1000).toFixed(1)}s`;
    meta.textContent = run.adopted_at
      ? `${base} · 已采纳 ${cnTime(run.adopted_at)}（${run.adopted_judgments || 0} 条判断）`
      : base + " · 未采纳";
    err.textContent = run.error || "";
    err.classList.toggle("hidden", !run.error);
    if (adoptBtn) {
      adoptBtn.disabled = !!run.error || !(run.seats || []).length;
      adoptBtn.textContent = run.adopted_at ? "重新采纳" : "采纳到原圆桌";
    }
  } else {
    meta.textContent = "尚无合并版结果";
    err.textContent = "";
    err.classList.add("hidden");
    if (adoptBtn) adoptBtn.disabled = true;
  }

  const merged = document.getElementById("qr-merged");
  const seats = (run && run.seats) || [];
  merged.classList.toggle("muted", !seats.length);
  merged.innerHTML = seats.length ? seats.map(s => {
    const js = (s.judgments || []).map(j => `<tr>
      <td>${escapeHtml(j.name || j.code || "—")}</td>
      <td class="qr-dir qr-${escapeHtml(j.direction || "")}">${escapeHtml(j.direction || "—")}</td>
      <td>${escapeHtml(j.basis || "—")}</td>
      <td>${escapeHtml(j.confidence || "—")}</td></tr>`).join("");
    return `<details class="qr-seat" open>
      <summary>${escapeHtml(s.name || "席位 " + s.seat_id)} <span class="muted">${(s.judgments || []).length} 条判断</span></summary>
      <div class="qr-view-text">${escapeHtml(s.view || "")}</div>
      ${js ? `<table class="qr-table"><thead><tr><th>标的</th><th>方向</th><th>依据</th><th>置信</th></tr></thead><tbody>${js}</tbody></table>` : ""}
    </details>`;
  }).join("") : "尚无合并版结果，点「一次调用生成」试试。";

  const original = document.getElementById("qr-original");
  const posts = qrData.original || [];
  original.classList.toggle("muted", !posts.length);
  original.innerHTML = posts.length ? posts.map(p => `<details class="qr-seat">
    <summary>${escapeHtml(p.name)} <span class="muted">${escapeHtml(p.source || "")} · ${escapeHtml(cnTime(p.updated_at))}</span></summary>
    <div class="qr-view-text">${escapeHtml(p.content || "")}</div>
  </details>`).join("") : "当日原版没有席位观点。";
}

async function qrGenerate() {
  const btn = document.getElementById("qr-run");
  if (btn.disabled) return;
  const date = document.getElementById("qr-date").value;
  if (!confirm("将用一次 LLM 调用生成 " + date + " 的全部席位短评（只写实验表，不动原圆桌页）。确认？")) return;
  btn.disabled = true;
  btn.textContent = "调用中…";
  try {
    const r = await API("POST", "/api/quickround/generate", { date });
    if (r.error) showToast("生成未完成：" + r.error);
    else showToast(`一次调用完成：${r.run.seats.length} 个席位，${r.run.prompt_tokens + r.run.completion_tokens} tokens`);
    await qrLoad();
  } catch (e) {
    showToast("生成失败：" + e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "一次调用生成";
  }
}

async function qrAdopt() {
  const btn = document.getElementById("qr-adopt");
  if (btn.disabled) return;
  const date = document.getElementById("qr-date").value;
  const again = (qrData.run && qrData.run.adopted_at);
  const msg = again
    ? "将用当前合并版结果覆盖更新 " + date + " 的正式观点与复盘（幂等，论坛不重复刷屏）。确认？"
    : "将把 " + date + " 的合并版结果写成正式观点、复盘判断与论坛存档（原圆桌页立即可见）。确认？";
  if (!confirm(msg)) return;
  btn.disabled = true;
  btn.textContent = "采纳中…";
  try {
    const r = await API("POST", "/api/quickround/adopt", { date });
    if (r.ok) {
      showToast(`已采纳：${r.posts} 席观点 / ${r.judgments} 条判断 / ${r.reviewed} 条判定`);
      await qrLoad();
    } else {
      showToast("采纳失败：未知错误");
    }
  } catch (e) {
    showToast("采纳失败：" + e.message);
  } finally {
    btn.disabled = false;
  }
}

// ===== 共识回测块：净方向分 vs 实际收益（方向 + 幅度偏差）=====
async function qrLoadBacktest() {
  const el = document.getElementById("qr-bt-body");
  if (!el) return;
  const horizon = document.getElementById("qr-bt-horizon").value;
  try {
    const r = await API("GET", "/api/quickround/backtest?horizon=" + encodeURIComponent(horizon));
    qrPaintBacktest(r);
  } catch (e) {
    el.innerHTML = `<span class="muted">回测加载失败：${escapeHtml(e.message)}</span>`;
  }
}

function qrPaintBacktest(r) {
  const el = document.getElementById("qr-bt-body");
  if (!el) return;
  if (!r || !r.n) {
    el.innerHTML = '<div class="muted">暂无成熟样本（需要已到期的观点日与真实行情）。</div>';
    return;
  }
  const s = r.summary || {};
  const sign = (v) => (v > 0 ? "+" : "") + v;
  // 偏差为负 = 共识比市场乐观（追高风险）；正 = 市场更强（共识保守）
  const cards = [
    ["样本", `${s.n ?? r.n} 条 / ${s.codes ?? "—"} 标的 / ${r.dates ?? "—"} 日`],
    ["满幅锚点 ANCHOR", `${r.anchor}%`],
    ["平均净方向分", sign(s.avg_score)],
    ["平均偏差", `${sign(s.avg_dev)}%`],
    ["平均绝对偏差", `${s.mae_dev}%`],
    ["方向一致率", s.dir_hit_rate == null ? "—" : `${s.dir_hit_rate}% (${s.dir_n}条)`],
  ].map(([k, v]) => `<div class="rt-index"><div class="name">${k}</div><div class="val">${escapeHtml(String(v))}</div></div>`).join("");
  const note = `<p class="muted">净方向分 −100~+100（置信×命中率加权）。预期收益 = 净分/100 × ${r.anchor}%（锚点=历史|收益|P90）。
    偏差 = 实际 − 预期：<span class="neg">负值=共识偏乐观（追高风险）</span>，<span class="pos">正值=市场更强（共识偏保守）</span>。
    方向一致率只统计明确方向样本（|净分|≥10 且 |收益|≥0.5%）。数据截至 ${escapeHtml(r.latest || "—")}。</p>`;
  const rows = (r.by_code || []).map(b => {
    const dv = b.avg_dev;
    const dcls = dv < 0 ? "neg" : (dv > 0 ? "pos" : "muted");
    return `<tr>
      <td>${escapeHtml(b.name || b.code)} <span class="muted">${escapeHtml(b.code)}</span></td>
      <td>${b.n}</td>
      <td class="${b.avg_score > 0 ? "pos" : (b.avg_score < 0 ? "neg" : "muted")}">${sign(b.avg_score)}</td>
      <td>${sign(b.avg_expected)}%</td>
      <td>${sign(b.avg_actual)}%</td>
      <td class="${dcls}">${sign(dv)}%</td>
      <td>${b.hit_rate == null ? "—" : b.hit_rate + "%"}</td>
    </tr>`;
  }).join("");
  el.innerHTML = `<div class="rt-indices">${cards}</div>${note}
    <div class="table-wrap"><table class="qr-table">
      <thead><tr><th>标的</th><th>样本</th><th>净方向分</th><th>预期收益</th><th>实际收益</th><th>偏差</th><th>方向一致</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="7" class="muted">无明细</td></tr>'}</tbody>
    </table></div>`;
}

// ===== 解读档案：程序生成、每日盘前/盘后各一份、下拉回看 =====
const QR_SESSION_LABEL = { pre: "盘前", post: "盘后" };

async function qrLoadReads(preferKey) {
  const body = document.getElementById("qr-read-body");
  const sel = document.getElementById("qr-read-key");
  if (!body || !sel) return;
  try {
    const list = await API("GET", "/api/quickround/reads");
    const items = list.items || [];
    const keys = items.map(x => x.date + "|" + x.session);
    const keep = preferKey || sel.value;
    sel.innerHTML = items.length
      ? items.map(x => `<option value="${escapeHtml(x.date + "|" + x.session)}">${escapeHtml(x.date)} · ${escapeHtml(QR_SESSION_LABEL[x.session] || x.session)}</option>`).join("")
      : '<option value="">暂无存档</option>';
    if (keep && keys.includes(keep)) sel.value = keep;
    sel.onchange = () => qrLoadReadOne();
    // 今日已生成的时段禁用按钮——每时段仅一次，由后端 409 + 唯一键共同保证
    const today = qrToday();
    for (const sess of ["pre", "post"]) {
      const btn = document.getElementById("qr-read-" + sess);
      if (!btn) continue;
      const done = items.some(x => x.date === today && x.session === sess);
      btn.disabled = done;
      btn.textContent = done ? QR_SESSION_LABEL[sess] + "已生成" : "生成" + QR_SESSION_LABEL[sess];
    }
    if (!items.length) {
      body.innerHTML = '<div class="muted">尚无解读存档。管理员点「生成盘前」或「生成盘后」创建第一份。</div>';
      return;
    }
    await qrLoadReadOne();
  } catch (e) {
    body.innerHTML = `<span class="muted">解读列表加载失败：${escapeHtml(e.message)}</span>`;
  }
}

async function qrLoadReadOne() {
  const body = document.getElementById("qr-read-body");
  const sel = document.getElementById("qr-read-key");
  const key = sel && sel.value;
  if (!body || !key || key.indexOf("|") < 0) return;
  const date = key.split("|")[0], session = key.split("|")[1];
  try {
    const r = await API("GET", "/api/quickround/reads?date=" + encodeURIComponent(date)
      + "&session=" + encodeURIComponent(session));
    mdFill(body, r.content || "");
    const stamp = r.updated_at || r.created_at || "";
    body.insertAdjacentHTML("beforeend",
      `<p class="muted">存档于 ${escapeHtml(cnTime(stamp, true) || date)} · ${escapeHtml(QR_SESSION_LABEL[session] || session)}生成</p>`);
  } catch (e) {
    body.innerHTML = `<span class="muted">解读加载失败：${escapeHtml(e.message)}</span>`;
  }
}

async function qrGenerateRead(session) {
  const btn = document.getElementById("qr-read-" + session);
  const label = QR_SESSION_LABEL[session] || session;
  if (!btn) return;
  btn.disabled = true;
  btn.textContent = "生成中…";
  try {
    await API("POST", "/api/quickround/reads/generate", { session });
    showToast("今日" + label + "解读已生成");
  } catch (e) {
    showToast("生成失败：" + e.message);
  } finally {
    // 按钮状态统一按实际存档刷新：成功→禁用，失败→恢复可点
    await qrLoadReads(qrToday() + "|" + session);
  }
}

// ===== 调仓记录：点选落库，净分/收益自动带 =====
async function qrLoadTrades() {
  const list = document.getElementById("qr-trade-list");
  const sel = document.getElementById("qr-trade-code");
  if (!list || !sel) return;
  try {
    const r = await API("GET", "/api/quickround/trades");
    const opts = r.options || [];
    const keep = sel.value;
    sel.innerHTML = opts.length
      ? opts.map(o => `<option value="${escapeHtml(o.code)}">${escapeHtml(o.name || o.code)} · 净分 ${o.score > 0 ? "+" : ""}${o.score}</option>`).join("")
      : '<option value="">暂无标的</option>';
    if (keep && opts.some(o => o.code === keep)) sel.value = keep;
    const rows = (r.items || []).map(x => {
      const actCls = x.action === "跟" ? "pos" : (x.action === "不跟" ? "neg" : "muted");
      const sc = x.net_score == null ? "—" : (x.net_score > 0 ? "+" : "") + x.net_score;
      const rt = x.ret_t1 == null ? "—" : (x.ret_t1 > 0 ? "+" : "") + x.ret_t1 + "%";
      return `<tr>
        <td>${escapeHtml(x.date)} <span class="muted">${escapeHtml(x.session === "pre" ? "盘前" : "盘后")}</span></td>
        <td>${escapeHtml(x.name || x.code)} <span class="muted">${escapeHtml(x.code)}</span></td>
        <td class="${actCls}">${escapeHtml(x.action)}</td>
        <td>${sc}</td>
        <td>${rt}</td>
        <td>${escapeHtml(x.reason || "")}</td>
      </tr>`;
    }).join("");
    list.innerHTML = `<div class="table-wrap"><table class="qr-table">
      <thead><tr><th>日期</th><th>标的</th><th>动作</th><th>净分</th><th>T+1</th><th>理由</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="6" class="muted">尚无记录。选标的、点动作、写理由，提交即可。</td></tr>'}</tbody>
    </table></div>`;
  } catch (e) {
    list.innerHTML = `<span class="muted">记录加载失败：${escapeHtml(e.message)}</span>`;
  }
}

async function qrTradeAdd() {
  const sel = document.getElementById("qr-trade-code");
  const on = document.querySelector("#qr-trade-panel .qr-act.on");
  const reason = document.getElementById("qr-trade-reason");
  const btn = document.getElementById("qr-trade-add");
  if (!sel || !sel.value) { showToast("请先选标的"); return; }
  if (!on) { showToast("请选择动作：跟 / 不跟 / 无关"); return; }
  btn.disabled = true;
  try {
    const r = await API("POST", "/api/quickround/trades",
      { code: sel.value, action: on.dataset.act, reason: reason.value, session: "post" });
    showToast(`已记录 · 净分 ${r.net_score > 0 ? "+" : ""}${r.net_score}`);
    reason.value = "";
    document.querySelectorAll("#qr-trade-panel .qr-act").forEach(x => x.classList.remove("on"));
    await qrLoadTrades();
  } catch (e) {
    showToast("记录失败：" + e.message);
  } finally {
    btn.disabled = false;
  }
}
