// 10-watchlist —— 自选关注页（与持仓 projects 解耦的轻量关注列表）
// 关注用户感兴趣但未必持仓的标的；需要完整行情/图表时「转为持仓标的」复用 /api/projects。

let wlItems = [];                 // 当前用户的自选列表（内存缓存）

// 代码识别：复用 /api/symbol/lookup 自动带出名称与品种（与新建标的弹窗同源）
let wlLookupSeq = 0;
async function wlLookup() {
  const codeEl = document.getElementById("wl-code");
  const nameEl = document.getElementById("wl-name");
  const mkEl = document.getElementById("wl-market");
  const hintEl = document.getElementById("wl-lookup-hint");
  if (!codeEl) return;
  const q = (codeEl.value || "").trim();
  if (q.length < 2) {
    if (hintEl) hintEl.textContent = "输入至少 2 个字符可自动识别名称与品种";
    return;
  }
  const seq = ++wlLookupSeq;
  let items = [];
  try {
    const r = await API("GET", "/api/symbol/lookup?q=" + encodeURIComponent(q));
    items = (r && r.items) || [];
  } catch (e) { items = []; }
  if (seq !== wlLookupSeq) return;     // 只认最后一次输入
  if (!items.length) { if (hintEl) hintEl.textContent = "未找到匹配，可手动填写名称"; return; }
  const c = items[0];                  // 取最相关的一条自动带出
  if (nameEl && c.name) nameEl.value = c.name;
  if (mkEl && c.market) mkEl.value = c.market;
  if (codeEl && c.display && !codeEl.value.includes(c.display)) codeEl.value = c.display;
  if (hintEl) hintEl.textContent = "已识别：" + (c.name || c.code) + "（" + marketLabel(c.market) + "）";
}

async function wlLoad() {
  try {
    wlItems = await API("GET", "/api/watchlist");
  } catch (e) {
    wlItems = [];
  }
  wlRenderList();
}

function wlRenderList() {
  const tb = document.querySelector("#wl-table tbody");
  if (!tb) return;
  if (!wlItems.length) {
    tb.innerHTML = `<tr><td colspan="4" class="muted">还没有关注的标的，上方添加你感兴趣的代码试试。</td></tr>`;
    const cnt = document.getElementById("wl-count");
    if (cnt) cnt.textContent = "共 0 条";
    return;
  }
  tb.innerHTML = wlItems.map(w => `
    <tr data-id="${w.id}">
      <td data-open="${w.id}" style="cursor:pointer" title="点击查看详情"><b>${escapeHtml(w.name || "")}</b>${w.code ? ` <span class="muted">${escapeHtml(w.code)}${marketTag(w.market)}</span>` : ""}</td>
      <td class="wl-note-cell">
        ${w.note ? escapeHtml(w.note) : '<span class="muted">—</span>'}
        <button class="link-edit" data-note="${w.id}" type="button">✎</button>
      </td>
      <td class="muted">${w.created_at ? w.created_at.slice(0, 10) : ""}</td>
      <td class="wl-ops">
        <button class="btn-mini" data-convert="${w.id}" type="button">转为持仓标的</button>
        <button class="btn-mini ghost" data-del="${w.id}" type="button">删除</button>
      </td>
    </tr>`).join("");
  const cnt = document.getElementById("wl-count");
  if (cnt) cnt.textContent = `共 ${wlItems.length} 条`;

  tb.querySelectorAll("[data-note]").forEach(btn => {
    btn.onclick = () => wlEditNote(parseInt(btn.getAttribute("data-note"), 10));
  });
  tb.querySelectorAll("[data-open]").forEach(td => {
    td.onclick = () => showView("watchlist", parseInt(td.getAttribute("data-open"), 10));
  });
  tb.querySelectorAll("[data-convert]").forEach(btn => {
    btn.onclick = () => wlConvert(parseInt(btn.getAttribute("data-convert"), 10));
  });
  tb.querySelectorAll("[data-del]").forEach(btn => {
    btn.onclick = () => wlDelete(parseInt(btn.getAttribute("data-del"), 10));
  });
}

// 行内编辑备注（点 ✎ 原地替换为输入框，失焦/回车保存）
function wlEditNote(id) {
  const w = wlItems.find(x => x.id === id);
  if (!w) return;
  const cell = document.querySelector(`#wl-table tbody tr[data-id="${id}"] .wl-note-cell`);
  if (!cell) return;
  cell.innerHTML = `<input class="dash-search wl-note-input" value="${escapeHtml(w.note || "")}" placeholder="备注（可选）" />`;
  const inp = cell.querySelector(".wl-note-input");
  inp.focus();
  let done = false;
  const save = async () => {
    if (done) return; done = true;
    const v = inp.value.trim();
    try {
      await API("PATCH", "/api/watchlist/" + id, { note: v });
      w.note = v;
      wlRenderList();
      showToast("备注已更新");
    } catch (e) { showToast("保存失败：" + (e.message || e)); wlRenderList(); }
  };
  inp.onblur = save;
  inp.onkeydown = (e) => {
    if (e.key === "Enter") { e.preventDefault(); save(); }
    if (e.key === "Escape") { done = true; wlRenderList(); }
  };
}

async function wlAdd(e) {
  e.preventDefault();
  const codeEl = document.getElementById("wl-code");
  const nameEl = document.getElementById("wl-name");
  const mkEl = document.getElementById("wl-market");
  const noteEl = document.getElementById("wl-note");
  const btn = document.getElementById("wl-add");
  const code = (codeEl && codeEl.value || "").trim();
  if (!code) { showToast("请填写标的代码"); if (codeEl) codeEl.focus(); return; }
  if (btn) btn.disabled = true;
  try {
    const w = await API("POST", "/api/watchlist", {
      code,
      name: (nameEl && nameEl.value || "").trim(),
      market: (mkEl && mkEl.value || "A"),
      note: (noteEl && noteEl.value || "").trim(),
    });
    wlItems.unshift(w);
    if (codeEl) codeEl.value = "";
    if (nameEl) nameEl.value = "";
    if (noteEl) noteEl.value = "";
    const hintEl = document.getElementById("wl-lookup-hint");
    if (hintEl) hintEl.textContent = "";
    wlRenderList();
    showToast("已加入自选");
  } catch (err) {
    showToast("添加失败：" + (err.message || err));
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function wlDelete(id) {
  if (!confirm("从自选列表移除该标的？")) return;
  try {
    await API("DELETE", "/api/watchlist/" + id);
    wlItems = wlItems.filter(x => x.id !== id);
    wlRenderList();
    showToast("已移除");
  } catch (e) { showToast("删除失败：" + (e.message || e)); }
}

// 转为持仓标的：复用 /api/projects 创建 project，之后在交易仪表台查看完整行情/图表
async function wlConvert(id) {
  const w = wlItems.find(x => x.id === id);
  if (!w) return;
  if (!confirm(`将「${w.name || w.code}」转为持仓标的？创建后可在交易仪表台查看行情与图表。`)) return;
  try {
    await API("POST", "/api/projects", {
      name: w.name || w.code,
      code: w.code,
      market: w.market,
      strategy: "",
      strategy_type: w.strategy_type || "momentum",
      bias: "neutral",
      category: "",
      position_shares: 0,
      position_cost: 0,
    });
    if (typeof loadProjects === "function") await loadProjects(false);  // 刷新交易仪表台标的缓存
    showToast("已转为持仓标的，可在「交易」查看");
  } catch (e) { showToast("转换失败：" + (e.message || e)); }
}

// 点击自选行 → 打开「标的详情」，结构与交易页个股详情完全一致（无需持仓，行情/建议按代码实时拉取）
let wlChartInst = null;
let wlDetail = null;       // 当前详情静态信息（来自 wlItems）
let wlChartData = null;    // 最近一次行情序列 {dates,closes,...}
let wlSuggest = null;      // 最近一次建议

async function wlShowDetail(id) {
  // 冷启动直链 #/watchlist/<id> 时 wlItems 还没加载，先拉一次列表兜底
  if (!wlItems.length) {
    try { await wlLoad(); } catch (e) { /* 加载失败下面会提示 */ }
  }
  const w = wlItems.find(x => x.id === id);
  if (!w) { showToast("自选标的不存在"); return; }
  wlDetail = w;
  wlChartData = null; wlSuggest = null;
  const main = document.getElementById("main");
  if (!main) return;
  main.innerHTML = `
    <div class="page-crumb">
      <button class="btn ghost sm" id="wl-back">← 自选</button>
      <span class="muted">标的详情</span>
    </div>
    <div class="panel">
      <h3>${escapeHtml(w.name || "")} <span class="muted">${escapeHtml(w.code || "")} · ${escapeHtml(marketLabel(w.market))}</span></h3>
      <div class="cat-edit-row">
        <span class="muted">备注</span>
        <span id="wl-detail-note">${w.note ? escapeHtml(w.note) : '<span class="muted">—</span>'}</span>
        <button class="btn-mini" id="wl-detail-edit-note" type="button">编辑</button>
      </div>
      <div class="muted">添加于 ${w.created_at ? escapeHtml(w.created_at.slice(0, 10)) : "—"}</div>
    </div>
    <div class="panel">
      <h3>最新操作建议 <button id="wl-btn-suggest" class="btn-mini" type="button">生成建议</button></h3>
      <div id="wl-suggestion" class="sug"><span class="muted">尚未生成，点「生成建议」按所选策略实时计算</span></div>
    </div>
    <div class="panel">
      <h3>策略设置</h3>
      <div class="cat-edit-row">
        <span class="muted">策略</span>
        <select id="wl-strategy" class="mini-select"></select>
        <span class="muted" id="wl-strategy-desc"></span>
        <span class="muted" id="wl-strategy-saved" style="color:#388bfd"></span>
      </div>
      <div class="muted">自选标的的策略会保存，并作为「生成建议」与「转为持仓标的」的默认策略。</div>
    </div>
    <div class="panel"><h3>预测线 vs 实际线</h3><div id="wlChart" class="chart"></div></div>
    <div class="panel">
      <h3>盈亏曲线</h3>
      <div class="muted">自选标的无持仓，暂无盈亏数据。转为持仓标的并填写持仓后在此显示。</div>
    </div>
    <div class="panel">
      <h3>持仓</h3>
      <div class="muted">当前为自选关注，未设置持仓。转为持仓标的后可记录持仓数量与成本价。</div>
    </div>
    <div class="panel wl-collapsed" id="wl-realtime-panel">
      <h3 class="wl-collapse-head">
        <span class="wl-collapse-title">
          <button type="button" class="wl-caret" id="wl-realtime-caret" aria-label="展开/收起实际行情"></button>实际行情（实际线）
        </span>
        <span class="muted" id="wl-chart-meta"></span>
      </h3>
      <div id="wl-realtime-body" class="wl-collapse-body">
        <div style="margin:6px 0 0"><button id="wl-refresh-chart" class="btn-mini" type="button">🔄 刷新行情</button></div>
        <div class="table-wrap" style="margin-top:10px">
          <table id="wl-price-table"><thead><tr><th>日期</th><th>收盘价</th></tr></thead><tbody></tbody></table>
        </div>
      </div>
    </div>
    <div class="panel">
      <h3>反馈实际操作</h3>
      <div class="muted">自选标的暂无反馈记录；转为持仓标的后可提交买入/卖出/持有反馈。</div>
    </div>
    <div class="panel">
      <button class="btn primary sm" id="wl-detail-convert" type="button">转为持仓标的</button>
      <button class="btn ghost sm" id="wl-detail-del" type="button">删除</button>
    </div>`;
  document.getElementById("wl-back").onclick = () => showView("watchlist");
  document.getElementById("wl-detail-edit-note").onclick = () => wlEditDetailNote(id);
  document.getElementById("wl-btn-suggest").onclick = () => wlLoadSuggest();
  document.getElementById("wl-refresh-chart").onclick = () => wlLoadChart(true);
  document.getElementById("wl-detail-convert").onclick = () => wlConvert(id);
  document.getElementById("wl-detail-del").onclick = () => wlDelete(id);
  // 策略下拉（取自 /api/strategies，与交易页同源）；默认选中已保存策略，切换即保存
  const sel = document.getElementById("wl-strategy");
  const desc = document.getElementById("wl-strategy-desc");
  const savedHint = document.getElementById("wl-strategy-saved");
  try {
    const cat = await API("GET", "/api/strategies");
    const keys = Object.keys(cat || {});
    sel.innerHTML = keys.map(k => `<option value="${k}">${escapeHtml((cat[k] && cat[k].name) || k)}</option>`).join("");
    if (w.strategy_type && keys.includes(w.strategy_type)) sel.value = w.strategy_type;
    const syncDesc = () => { const c = cat[sel.value]; desc.textContent = (c && c.desc) ? c.desc : ""; };
    sel.onchange = async () => {
      syncDesc();
      await wlSaveStrategy(id, sel.value);
      if (savedHint) { savedHint.textContent = "已保存 ✓"; setTimeout(() => { savedHint.textContent = ""; }, 1500); }
      await wlLoadChart(false);   // 用新策略重算预测线（价格走缓存，不重拉行情）
      await wlLoadSuggest();      // 同步刷新完整操作建议（含置信/理由）
    };
    syncDesc();
  } catch (e) {
    sel.innerHTML = '<option value="momentum">动量</option>';
    if (w.strategy_type && w.strategy_type !== "momentum") sel.value = w.strategy_type;
    sel.onchange = async () => {
      await wlSaveStrategy(id, sel.value);
      await wlLoadChart(false);
      await wlLoadSuggest();
    };
  }
  // 实际行情面板默认折叠（#wl-realtime-panel 已带 .wl-collapsed），点击标题展开/收起
  const rtPanel = document.getElementById("wl-realtime-panel");
  if (rtPanel) {
    rtPanel.querySelector(".wl-collapse-head").addEventListener("click", () => {
      rtPanel.classList.toggle("wl-collapsed");
    });
  }
  await wlLoadChart(false);
}

// 行情图（对齐交易页「预测线 vs 实际线」风格：实际线 + 预测价/上下界虚线，失败给出可见提示）
function wlRenderPriceChart() {
  const el = document.getElementById("wlChart");
  if (!el || !wlChartData) return;
  if (typeof window.echarts === "undefined") {
    el.innerHTML = '<div class="chart-fallback">图表库（ECharts）加载失败，请刷新页面重试。</div>';
    return;
  }
  const ct = chartTheme();
  const mpDates = wlChartData.dates;
  const mpVals = wlChartData.closes;
  // 策略预测价曲线（贯穿历史 + 外推未来 5 日），与交易页个股详情同款
  const curve = (wlChartData.strategy_curve) || [];
  const scDates = curve.map(p => p.date);
  const scPred = curve.map(p => p.predicted_price);
  const scLow = curve.map(p => p.predicted_low);
  const scHigh = curve.map(p => p.predicted_high);
  const allDates = [...new Set([...mpDates, ...scDates])].sort();
  const closeByDate = {};
  mpDates.forEach((d, i) => { closeByDate[d] = mpVals[i]; });
  const sigColor = s => s === "BUY" ? "#f85149" : s === "SELL" ? "#388bfd" : "#d29922";
  const predMarkers = curve
    .filter(pt => pt && pt.signal && closeByDate[pt.date] != null)
    .map(pt => {
      const isHold = pt.signal === "HOLD";
      const base = closeByDate[pt.date];
      const y = isHold ? base * 1.009 : (pt.signal === "BUY" ? base * 1.004 : base * 0.996);
      return {
        value: [pt.date, y], signal: pt.signal,
        symbol: isHold ? "diamond" : "triangle",
        symbolRotate: (!isHold && pt.signal === "SELL") ? 180 : 0,
        symbolSize: isHold ? 9 : 15,
        itemStyle: { color: sigColor(pt.signal), borderColor: ct.mark, borderWidth: 1, opacity: isHold ? 0.6 : 1 },
        label: { show: false },
      };
    });
  if (!wlChartInst || wlChartInst.getDom() !== el) {
    if (wlChartInst && wlChartInst.getDom()) try { wlChartInst.dispose(); } catch (e) {}
    wlChartInst = echarts.init(el);
  }
  wlChartInst.setOption({
    backgroundColor: "transparent",
    tooltip: { trigger: "axis", valueFormatter: v => (v == null ? "—" : v) },
    legend: { textStyle: { color: ct.axis }, data: ["实际行情", "策略预测价", "预测上界", "预测下界", "历史建议"] },
    grid: { left: 52, right: 16, top: 30, bottom: 36 },
    xAxis: { type: "category", data: allDates, axisLabel: { color: ct.axis } },
    yAxis: { scale: true, axisLabel: { color: ct.axis } },
    series: [
      { name: "实际行情", type: "line", showSymbol: false,
        data: allDates.map(d => { const i = mpDates.indexOf(d); return i >= 0 ? mpVals[i] : null; }),
        itemStyle: { color: ct.actual }, lineStyle: { width: 1.6 } },
      { name: "策略预测价", type: "line", showSymbol: false, connectNulls: true,
        data: allDates.map(d => { const i = scDates.indexOf(d); return i >= 0 ? scPred[i] : null; }),
        lineStyle: { type: "dashed", width: 1.8, color: ct.gold }, itemStyle: { color: ct.gold } },
      { name: "预测上界", type: "line", showSymbol: false, connectNulls: true,
        data: allDates.map(d => { const i = scDates.indexOf(d); return i >= 0 ? scHigh[i] : null; }),
        lineStyle: { type: "dotted", width: 1, color: ct.goldSoft }, itemStyle: { color: ct.goldSoft } },
      { name: "预测下界", type: "line", showSymbol: false, connectNulls: true,
        data: allDates.map(d => { const i = scDates.indexOf(d); return i >= 0 ? scLow[i] : null; }),
        lineStyle: { type: "dotted", width: 1, color: ct.goldSoft }, itemStyle: { color: ct.goldSoft } },
      { name: "历史建议", type: "scatter", data: predMarkers, z: 10 },
    ],
  }, true);
  window.addEventListener("resize", () => { wlChartInst && wlChartInst.resize(); });
}

// 操作建议：实时按代码拉历史序列后用同一套策略引擎计算（与交易页 predict 同源）
async function wlLoadSuggest() {
  const btn = document.getElementById("wl-btn-suggest");
  const sug = document.getElementById("wl-suggestion");
  if (!wlDetail) return;
  if (btn) { btn.disabled = true; btn.textContent = "生成中…"; }
  try {
    const stype = (document.getElementById("wl-strategy") || {}).value || "momentum";
    const r = await API("POST", "/api/watchlist/" + wlDetail.id + "/suggest", { strategy_type: stype });
    wlSuggest = r;
    wlFillSuggestion(r);
    wlRenderPriceChart();   // 叠加预测线
  } catch (e) {
    if (sug) sug.innerHTML = `<span class="muted">建议生成失败：${escapeHtml(e.message || e)}</span>`;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "生成建议"; }
  }
}

// 填充「最新操作建议」面板（兼容 latest_suggestion 与 suggest 接口的返回字段）
function wlFillSuggestion(o) {
  const sug = document.getElementById("wl-suggestion");
  if (!sug || !o) return;
  const sig = o.signal || "—";
  const sigColor = sig === "BUY" ? "#f85149" : sig === "SELL" ? "#388bfd" : "#d29922";
  let html = `<div style="margin-bottom:6px"><b style="color:${sigColor}">${sig}</b>`;
  if (o.confidence != null) html += ` <span class="muted">· 置信 ${(o.confidence * 100).toFixed(0)}%</span>`;
  if (o.model) html += ` <span class="muted">· 模型 ${escapeHtml(o.model)}</span>`;
  html += `</div>`;
  if (o.note) html += `<div class="md-body">${escapeHtml(o.note)}</div>`;
  if (o.predicted_price != null) html += `<div class="muted" style="margin-top:6px">预测价 ${o.predicted_price}（${o.predicted_low} ~ ${o.predicted_high}）</div>`;
  sug.innerHTML = html;
}

async function wlLoadChart(force) {
  const meta = document.getElementById("wl-chart-meta");
  const el = document.getElementById("wlChart");
  if (!wlDetail) return;
  if (meta) meta.textContent = "加载中…";
  try {
    const r = await API("GET", "/api/watchlist/" + wlDetail.id + "/chart" + (force ? "?force=1" : ""));
    wlChartData = r;
    if (meta) meta.textContent = `来源 ${r.source} · ${r.count} 个交易日（${r.start} ~ ${r.end}）· 最新 ${r.latest_close}`;
    wlRenderPriceChart();
    if (r.latest_suggestion) wlFillSuggestion(r.latest_suggestion);   // 默认用曲线末点填充“最新操作建议”
    const tb = document.querySelector("#wl-price-table tbody");
    if (tb) {
      const n = Math.min(30, r.dates.length);
      const start = r.dates.length - n;
      tb.innerHTML = r.dates.slice(-n).map((d, i) => `<tr><td>${d}</td><td>${r.closes[start + i]}</td></tr>`).join("");
    }
  } catch (e) {
    if (meta) meta.textContent = "";
    if (el) el.innerHTML = `<div class="chart-fallback">行情获取失败：${escapeHtml(e.message || e)}<br/>可稍后重试，或先「转为持仓标的」在交易页查看完整图表。</div>`;
  }
}

// 保存详情页选中的策略（落入 watchlist_items，重开仍生效）
async function wlSaveStrategy(id, stype) {
  try {
    const r = await API("PATCH", "/api/watchlist/" + id, { strategy_type: stype });
    const w = wlItems.find(x => x.id === id);
    if (w) w.strategy_type = (r && r.strategy_type) || stype;
    showToast("策略已保存：" + (stype || "momentum"));
  } catch (e) {
    showToast("策略保存失败：" + (e.message || e));
  }
}

// 详情页内编辑备注（保存后重渲染详情）
async function wlEditDetailNote(id) {
  const w = wlItems.find(x => x.id === id);
  if (!w) return;
  const span = document.getElementById("wl-detail-note");
  if (!span) return;
  span.innerHTML = `<input class="dash-search wl-note-input" value="${escapeHtml(w.note || "")}" placeholder="备注（可选）" style="max-width:260px" />`;
  const inp = span.querySelector(".wl-note-input");
  inp.focus();
  let done = false;
  const save = async () => {
    if (done) return; done = true;
    const v = inp.value.trim();
    try {
      await API("PATCH", "/api/watchlist/" + id, { note: v });
      w.note = v;
      showToast("备注已更新");
    } catch (e) { showToast("保存失败：" + (e.message || e)); }
    await wlShowDetail(id);
  };
  inp.onblur = save;
  inp.onkeydown = (e) => {
    if (e.key === "Enter") { e.preventDefault(); save(); }
    if (e.key === "Escape") { done = true; wlShowDetail(id); }
  };
}

async function renderWatchlist() {
  const main = document.getElementById("main");
  if (!main) return;
  main.innerHTML = `
    <div class="page">
      <div class="page-head">
        <div><h1>自选关注</h1><p class="page-sub">关注感兴趣但尚未持仓的标的，需要深入研究时一键转为持仓标的</p></div>
      </div>

      <div class="panel">
        <h3>添加关注</h3>
        <form id="wl-form" class="inline">
          <input id="wl-code" class="dash-search" placeholder="标的代码（如 600519.SH / 510300）" style="flex:1.2" />
          <button class="btn ghost sm" id="wl-lookup" type="button">识别</button>
          <input id="wl-name" class="dash-search" placeholder="名称（可留空，识别后自动带出）" style="flex:1.4" />
          <select id="wl-market" class="mini-select">
            <option value="A">A股</option>
            <option value="HK">港股</option>
            <option value="US">美股</option>
            <option value="fund">基金</option>
          </select>
          <input id="wl-note" class="dash-search" placeholder="备注（可选）" style="flex:1.4" />
          <button class="btn primary sm" id="wl-add" type="submit">加入自选</button>
        </form>
        <div class="muted" id="wl-lookup-hint" style="margin-top:6px">输入至少 2 个字符可自动识别名称与品种</div>
      </div>

      <div class="panel">
        <h3>关注列表 <span class="muted" id="wl-count"></span></h3>
        <div class="table-wrap">
          <table class="table" id="wl-table">
            <thead><tr>
              <th>标的</th><th>备注</th><th>添加日期</th><th>操作</th>
            </tr></thead>
            <tbody><tr><td colspan="4" class="muted">加载中…</td></tr></tbody>
          </table>
        </div>
      </div>
    </div>`;

  const form = document.getElementById("wl-form");
  if (form) form.onsubmit = wlAdd;
  const lookupBtn = document.getElementById("wl-lookup");
  if (lookupBtn) lookupBtn.onclick = wlLookup;
  const codeEl = document.getElementById("wl-code");
  if (codeEl) {
    codeEl.addEventListener("blur", wlLookup);
    codeEl.addEventListener("input", () => {
      clearTimeout(wlLookup._t);
      wlLookup._t = setTimeout(wlLookup, 450);
    });
  }
  await wlLoad();
}
