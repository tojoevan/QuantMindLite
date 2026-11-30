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
          <span class="muted" id="qr-meta"></span>
        </div>
        <p class="muted">一次提示词带上全部席位设定与同一份简报，后端只调用一次 LLM。结果存独立表，原圆桌页与复盘链路不受影响。</p>
        <div id="qr-error" class="qr-error hidden"></div>
      </div>
      <div class="qr-grid">
        <div class="panel"><h3>合并版 · 一次调用</h3><div id="qr-merged" class="muted">加载中…</div></div>
        <div class="panel"><h3>原版 · 席位原文</h3><div id="qr-original" class="muted">加载中…</div></div>
      </div>
    </div>`;
  document.getElementById("qr-date").onchange = () => qrLoad();
  const run = document.getElementById("qr-run");
  run.classList.toggle("hidden", !(me && me.is_admin));
  run.onclick = qrGenerate;
  await qrLoad();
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
  if (run) {
    meta.textContent = `${run.provider || "—"} / ${run.model || "—"} · ${run.prompt_tokens + run.completion_tokens} tokens · ${(run.duration_ms / 1000).toFixed(1)}s`;
    err.textContent = run.error || "";
    err.classList.toggle("hidden", !run.error);
  } else {
    meta.textContent = "尚无合并版结果";
    err.textContent = "";
    err.classList.add("hidden");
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
    <summary>${escapeHtml(p.name)} <span class="muted">${escapeHtml(p.source || "")} · ${escapeHtml((p.updated_at || "").slice(0, 16).replace("T", " "))}</span></summary>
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
