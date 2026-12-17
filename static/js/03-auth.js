// 03-auth —— 登录门禁 / 多用户 / 游客模式 / 抽屉菜单 / 启动
// ===== 登录门禁 / 多用户 =====
async function boot() {
  if (await handleOidcHash()) return;   // 统一认证回调带回的一次性码/错误
  if (!token) { enterGuest(); return; }   // 未登录默认进入游客模式，不弹登录窗
  API("GET", "/api/auth/me").then(u => {
    me = u; localStorage.setItem("qw_user", JSON.stringify(u));
    enterApp();
  }).catch(() => { doLogout(); enterGuest(); });
}

function enterApp() {
  // 进入登录态即退出游客态。必须在此复位：游客点顶栏「圆桌/论坛」时走的是
  // showAuth("login") 直达门禁（不经 exitGuestToLogin），若不复位，登录成功后
  // renderRoundtable/renderForum 的 isGuest 判空会再次弹登录页，形成死循环，
  // 只能靠刷新页面恢复。
  isGuest = false;
  document.body.classList.remove("guest-mode");
  hideAuth();
  renderUserChip();
  renderNavForRole();
  // 只刷新标的列表，落地视图交给统一路由：优先 URL 里的视图（刷新/直链），否则默认首页。
  // replace=true —— 首次落地不额外塞一条历史，避免「后退一步回到无 hash 的空状态」。
  loadProjects(false).then(() => {
    const v = initialView();
    showView(v.name, v.arg, { replace: true });
  });
}

function showAuth(view) {
  document.body.classList.remove("guest-mode");   // 离开游客模式（移动端恢复顶部文字链接）
  document.getElementById("user-chip").classList.add("hidden");
  document.getElementById("nav-users").classList.add("hidden");
  if (typeof hideOpsPill === "function") hideOpsPill();   // 门禁页不该露出运行状态
  document.getElementById("auth-screen").classList.remove("hidden");
  setAuthView(view || "login");
}
function hideAuth() { document.getElementById("auth-screen").classList.add("hidden"); }

function setAuthView(view) {
  document.getElementById("form-login").classList.toggle("hidden", view !== "login");
  document.getElementById("form-register").classList.toggle("hidden", view !== "register");
  document.getElementById("form-forgot").classList.toggle("hidden", view !== "forgot");
  document.getElementById("tab-login").classList.toggle("active", view === "login");
  document.getElementById("tab-register").classList.toggle("active", view === "register");
  const msg = document.getElementById("auth-msg");
  msg.textContent = ""; msg.style.color = "";
}

function onAuthSuccess(r) {
  token = r.token;
  me = { id: r.id || null, email: r.email, is_admin: !!r.is_admin };
  localStorage.setItem("qw_token", token);
  localStorage.setItem("qw_user", JSON.stringify(me));
  enterApp();
}

function doLogout() {
  if (token) API("POST", "/api/auth/logout").catch(() => {});
  token = ""; me = null;
  localStorage.removeItem("qw_token");
  localStorage.removeItem("qw_user");
}

// 身份胶囊：头像（邮箱首字母）+ 用户名 + 角色徽章 + 退出。
// 三段原本是裸文字并排（用户名、管理员、退出挤在一起、无边界），现在收进一个胶囊里，
// 与左侧的导航/工具两组明确分开；头像用邮箱首字母，窄屏隐藏用户名时也还能认出是谁。
function renderUserChip() {
  const chip = document.getElementById("user-chip");
  if (!me) { chip.classList.add("hidden"); return; }
  chip.classList.remove("hidden");
  const account = (me.email || "").split("@")[0] || me.email || "";
  const initial = (account || "?").slice(0, 1).toUpperCase();
  // 角色不再占一段文字宽度，收成头像右下角的盾形角标（见 .uc-role）。
  // 角标本体就是盾牌轮廓 —— 11px 圆底里再塞图案必然糊成一团，不如让形状自己说话。
  // 语义靠 title + aria-label 兜底；非管理员此处为空，对比本身就是信息。
  const roleMark = me.is_admin
    ? `<span class="uc-role" title="管理员" aria-label="管理员" role="img">`
      + `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 1.6 3.4 5.4v6.3c0 5.3 3.6 9.9 8.6 11.1 5-1.2 8.6-5.8 8.6-11.1V5.4L12 1.6Z"/></svg></span>`
    : ``;
  // 头像本身是装饰性首字母，但有角色角标时不能整块 aria-hidden，否则角标语义被一并吞掉
  chip.innerHTML = `<span class="uc-avatar"${me.is_admin ? `` : ` aria-hidden="true"`}>${escapeHtml(initial)}${roleMark}</span>`
    + `<span class="uc-name" title="${escapeHtml(me.email || "")}">${escapeHtml(account)}</span>`
    + `<span class="uc-div" aria-hidden="true"></span>`
    + `<button id="btn-logout" class="uc-out" type="button" title="退出登录">退出</button>`;
  document.getElementById("btn-logout").onclick = () => { doLogout(); enterGuest(); };
}

// 顶栏 / 移动端导航抽屉的按角色显隐（P6：原 renderSidebarForRole——侧栏已删除，改名以符实）
function renderNavForRole() {
  const admin = !!(me && me.is_admin);
  ["nav-users", "drawer-users"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.toggle("hidden", !admin);
  });
  // 圆桌入口：所有登录用户可见（生成/管理仅管理员可操作）
  ["btn-roundtable", "drawer-roundtable"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.remove("hidden");
  });
  // 顶栏健康度徽标同属「按角色显隐」：登录/退出/切游客都在这里收口。
  // typeof 守卫——本文件先于 04-about-users.js 加载，boot() 早于其定义执行。
  if (typeof refreshOpsPill === "function") refreshOpsPill();
}

// ===== 游客模式（只读 · 无需登录 · 仅展示 000002.SZ）=====
// 退出游客模式、回到登录门禁
function exitGuestToLogin() {
  isGuest = false;
  currentId = null;   // 游客标的 id 对登录态无效，强制登录后重新选择
  // 清空游客横幅 / 拉取状态等残留，避免登录页遮罩下透出旧内容
  document.getElementById("main").innerHTML = "";
  closeMenu();                       // 关掉可能开着的导航抽屉
  renderNavForRole();
  showAuth("login");
}

// 进入游客模式（只读，无法增删/编辑）
// P7：游客与登录用户一样落地「资讯工作台」——资讯是公开内容，无需登录即可阅读；
// 圆桌/论坛入口对游客仍可见，点击会落到登录门禁，作为登录引导。
async function enterGuest() {
  isGuest = true;
  token = "";
  document.body.classList.add("guest-mode");   // 移动端游客无抽屉，保留顶部文字链接
  hideAuth();
  document.getElementById("user-chip").classList.add("hidden");
  document.getElementById("nav-users")?.classList.add("hidden");
  if (typeof hideOpsPill === "function") hideOpsPill();   // 游客无权限，徽标不显示
  closeMenu();                       // P6：侧栏已删除，收起可能开着的导航抽屉
  // 公开标的列表：资讯页用不到，但「交易仪表台」下钻要用，顺手预取（失败不阻断落地）
  try {
    projects = (await guestApi("GET", "/api/guest/projects")) || [];
  } catch (e) {
    projects = [];
  }
  // 落地视图同样交给统一路由（游客直链 #/dashboard 等也生效；受限页会落登录门禁）
  const v = initialView();
  showView(v.name, v.arg, { replace: true });
}

// 游客只读视图：仅图表 + 最新建议 + 行情表，无增删/编辑控件
async function renderGuestProject(p) {
  document.getElementById("main").innerHTML = `
    <div class="guest-banner">
      <div><b>游客模式</b> · 只读浏览 · 仅展示 ${escapeHtml(p.code || "")}</div>
      <div class="guest-banner-actions">
        <button class="btn-mini ghost" id="g-refresh">🔄 拉取最新行情</button>
        <button class="btn-mini ghost" id="g-login2">登录 / 注册</button>
      </div>
    </div>
    <div id="g-refresh-status" class="guest-refresh-status muted">正在检查最新行情…</div>
    <div class="panel">
      <h3>${p.name} <span class="muted">${p.code || ""} · ${escapeHtml(marketLabel(p.market))}</span></h3>
      <div id="note-wrap"></div>
    </div>
    <div class="panel"><h3>最新操作建议</h3><div id="suggestion" class="sug"><span class="muted">尚未生成</span></div></div>
    <div class="panel"><h3>预测线 vs 实际线
      <span class="range-pick" id="range-pick">
        <button data-d="0">全部</button>
        <button data-d="30">30天</button>
        <button data-d="60" class="on">60天</button>
        <button data-d="90">90天</button>
        <button data-d="180">180天</button>
        <button data-d="365">365天</button>
      </span>
    </h3><div id="priceChart" class="chart"></div></div>
    <div class="panel"><h3>盈亏曲线</h3><div id="pnlChart" class="chart"></div></div>
    <div class="panel">
      <h3>实际行情（实际线）</h3>
      <div class="table-wrap" style="margin-top:10px">
        <table id="price-table"><thead><tr><th>日期</th><th>收盘价</th></tr></thead><tbody></tbody></table>
      </div>
    </div>`;
  document.getElementById("g-login2").onclick = exitGuestToLogin;
  document.getElementById("g-refresh").onclick = guestRefresh;
  renderNoteView();
  await loadConsensusForHover();
  await refreshGuestView();
  setupRangePick();
  guestRefresh();   // 进入游客模式即自动检查/拉取最新行情（后端限频：每天仅实际拉取一次）
}

async function refreshGuestView() {
  if (!isGuest) return;   // 期间已退出游客模式（如点了登录），不再渲染
  const data = await guestApi("GET", `/api/guest/projects/${currentId}/chart`);
  fillSuggestion(data);
  fillPriceTable(data, 30);
  renderCharts(data);
}

// 游客模式：拉取最新行情（后端限频：每天仅实际调用一次数据源；当天数据已存在则提示无需重复）
async function guestRefresh() {
  const status = document.getElementById("g-refresh-status");
  const btn = document.getElementById("g-refresh");
  if (status) { status.textContent = "正在检查最新行情…"; status.className = "guest-refresh-status muted"; }
  if (btn) btn.disabled = true;
  try {
    const r = await guestApi("GET", `/api/guest/projects/${currentId}/refresh`);
    if (status) {
      status.textContent = r.message || "已完成行情检查";
      status.className = "guest-refresh-status " + (r.error ? "err" : (r.updated ? "ok" : "muted"));
    }
    if (r.updated) {
      await refreshGuestView();   // 重新拉取图表（含最新行情）
      showToast("行情已更新，图表已刷新");
    }
    // 同步后标的名称已更新为股票名称，刷新当前游客面板标题
    if (r.name) {
      const gp = projects.find(x => x.id === currentId);
      if (gp) gp.name = r.name;
      const title = document.querySelector("#main .panel h3");
      const mk = escapeHtml(marketLabel(gp ? gp.market : "A"));
      if (title) title.innerHTML = `${escapeHtml(r.name)} <span class="muted">${gp ? escapeHtml(gp.code || "") : ""} · ${mk}</span>`;
    }
  } catch (e) {
    if (status) { status.textContent = "行情检查失败：" + e.message; status.className = "guest-refresh-status err"; }
  } finally {
    if (btn) btn.disabled = false;
  }
}

// 登录 / 注册 / 找回密码 表单绑定
document.getElementById("tab-login").onclick = () => setAuthView("login");
document.getElementById("tab-register").onclick = () => setAuthView("register");
document.getElementById("link-forgot").onclick = () => setAuthView("forgot");
document.getElementById("link-back").onclick = () => setAuthView("login");
document.getElementById("btn-guest").onclick = enterGuest;

document.getElementById("form-login").onsubmit = async (e) => {
  e.preventDefault();
  const msg = document.getElementById("auth-msg");
  try {
    const r = await API("POST", "/api/auth/login", {
      email: document.getElementById("login-email").value,
      password: document.getElementById("login-pw").value,
    });
    onAuthSuccess(r);
  } catch (err) { msg.style.color = "#f85149"; msg.textContent = "登录失败：" + err.message; }
};

document.getElementById("form-register").onsubmit = async (e) => {
  e.preventDefault();
  const msg = document.getElementById("auth-msg");
  const pw = document.getElementById("reg-pw").value;
  const pw2 = document.getElementById("reg-pw2").value;
  if (pw !== pw2) { msg.style.color = "#f85149"; msg.textContent = "两次输入的密码不一致"; return; }
  try {
    const r = await API("POST", "/api/auth/register", { email: document.getElementById("reg-email").value, password: pw });
    onAuthSuccess(r);
  } catch (err) { msg.style.color = "#f85149"; msg.textContent = "注册失败：" + err.message; }
};

document.getElementById("form-forgot").onsubmit = async (e) => {
  e.preventDefault();
  const msg = document.getElementById("auth-msg");
  try {
    await API("POST", "/api/auth/forgot-password", { email: document.getElementById("forgot-email").value });
    msg.style.color = "#3fb950";
    msg.textContent = "已提交，请等待管理员重置密码（重置后由管理员通过邮件告知新密码）。";
  } catch (err) { msg.style.color = "#f85149"; msg.textContent = "提交失败：" + err.message; }
};

// ===== Study3D ID 统一认证（OIDC）=====
const OIDC_ERROR_MESSAGES = {
  oidc_not_configured: "Study3D ID 登录尚未配置，请使用本地账号登录。",
  oidc_denied: "你已取消 Study3D ID 授权。",
  oidc_state_invalid: "登录请求已过期或校验失败，请重新点击「使用 Study3D ID 登录」。",
  oidc_unavailable: "暂时无法连接 Study3D ID，请稍后重试。",
  oidc_token_failed: "Study3D ID 登录校验失败，请重试。",
  oidc_id_token_invalid: "Study3D ID 返回的身份凭证无效，请重试。",
  oidc_email_unverified: "该 Study3D ID 账号没有已验证邮箱，无法登录慢量化。",
  oidc_email_invalid: "该 Study3D ID 账号的邮箱格式无效。",
  oidc_email_conflict: "该邮箱已存在慢量化本地账号。请先用本地密码登录；如需绑定 Study3D ID，请联系管理员。",
  oidc_account_disabled: "账号已被停用，请联系管理员。",
  oidc_account_missing: "账号关联异常，请联系管理员处理。",
  oidc_failed: "Study3D ID 登录失败，请重试。"
};

function oidcAuthMessage(text) {
  showAuth("login");
  const msg = document.getElementById("auth-msg");
  if (msg) { msg.style.color = "#f85149"; msg.textContent = text; }
}

function clearClientAuthState() {
  token = ""; me = null;
  try { localStorage.removeItem("qw_token"); localStorage.removeItem("qw_user"); } catch (e) {}
}

async function handleOidcHash() {
  const h = window.location.hash || "";
  if (h.startsWith("#sso_code=")) {
    let code = "";
    try { code = decodeURIComponent(h.slice("#sso_code=".length)); } catch (e) { code = ""; }
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    // 同步清掉旧的本地登录态，避免后续脚本（如 04-about-users 的顶栏巡检）
    // 在换码完成前用旧 token 发请求；新会话会由 onAuthSuccess 重新写入。
    clearClientAuthState();
    if (!code) { oidcAuthMessage(OIDC_ERROR_MESSAGES.oidc_failed); return true; }
    try {
      const r = await API("POST", "/api/auth/oidc/exchange", { code });
      onAuthSuccess(r);
    } catch (err) {
      oidcAuthMessage("Study3D ID 登录失败：" + (err.message || "请重试"));
    }
    return true;
  }
  if (h.startsWith("#sso_error=")) {
    let reason = "";
    try { reason = decodeURIComponent(h.slice("#sso_error=".length)); } catch (e) { reason = ""; }
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    clearClientAuthState();
    oidcAuthMessage(OIDC_ERROR_MESSAGES[reason] || OIDC_ERROR_MESSAGES.oidc_failed);
    return true;
  }
  return false;
}

async function initOidcUi() {
  try {
    const r = await fetch("/api/auth/oidc/status");
    if (!r.ok) return;
    const data = await r.json();
    if (!data || !data.enabled) return;
    const block = document.getElementById("auth-oidc-block");
    if (block) block.classList.remove("hidden");
    const tabs = document.querySelector("#auth-screen .auth-tabs");
    if (tabs) tabs.classList.add("hidden");
    const regTab = document.getElementById("tab-register");
    if (regTab) regTab.classList.add("hidden");
    const regForm = document.getElementById("form-register");
    if (regForm) regForm.classList.add("hidden");
    const subtitle = document.querySelector("#auth-screen .auth-card > p.muted");
    if (subtitle) subtitle.textContent = "使用 Study3D ID 或本地账号登录";
    const btn = document.getElementById("btn-oidc");
    if (btn) btn.onclick = () => { window.location.href = "/api/auth/oidc/login"; };
  } catch (e) { /* 认证状态接口不可用则保持本地登录 */ }
}

initOidcUi();
boot();

// ===== 移动端导航抽屉（P6：原「侧栏抽屉」改为纯导航抽屉）=====
// ⚠️ openMenu / closeMenu 会在 boot() 引导链中被同步调用（此时本文件尚未执行到此处），
// 若用模块级 const 持有元素会命中 TDZ（Cannot access before initialization），
// 导致 enterGuest / showView 中断、游客态落地视图为 null。故一律惰性查找。
function openMenu() {
  const d = document.getElementById("nav-drawer");
  const b = document.getElementById("backdrop");
  if (!d) return;
  d.classList.add("open");
  if (b) b.classList.add("show");
}
function closeMenu() {
  const d = document.getElementById("nav-drawer");
  const b = document.getElementById("backdrop");
  if (d) d.classList.remove("open");
  if (b) b.classList.remove("show");
}
const menuBtn = document.getElementById("menu-btn");
const drawerClose = document.getElementById("nav-drawer-close");
const backdrop = document.getElementById("backdrop");
if (menuBtn) menuBtn.addEventListener("click", openMenu);
if (drawerClose) drawerClose.addEventListener("click", closeMenu);
if (backdrop) backdrop.addEventListener("click", closeMenu);
