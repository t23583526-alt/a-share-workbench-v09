import {
  deletePosition,
  fetchCandidates,
  fetchDashboard,
  fetchRealtimeQuotes,
  fetchStockKline,
  fetchStrategyLab,
  getLedgerExportUrl,
  isOfflineMode,
  patchUpdatePosition,
  postAddTracking,
  postAddWatchlist,
  postClosePosition,
  postCreatePosition,
  postCreateShadowStrategy,
  postPromoteStrategy,
  postSyncRealData,
} from "./api.js";
import {
  fmtRmb,
  fmtSignedPct,
  pctClass,
  renderActiveHoldings,
  renderAlertCards,
  renderCandidatesModalContent,
  renderDiagnosisCard,
  renderEquityChart,
  renderFocusCard,
  renderHealthPopover,
  renderKlineChart,
  renderLabKpis,
  renderLedgerRows,
  renderPersonalPositions,
  renderPersonalSummary,
  renderRacingCompare,
  renderRegimePopover,
} from "./components.js";

const state = {
  activeTab: "decision",
  holdingTab: "strategy", // 若无个人持仓默认切到策略持仓，一旦有个人持仓自动展示个人持仓
  holdingTabUserPicked: false,
  lightOverride: "real",
  ledgerFilter: "all",
  ledgerSearch: "",
  ledgerSortKey: "entryDate",
  ledgerSortDir: "desc",
  autoRefreshRt: true,
  dashboard: null,
  lab: null,
};

function showToast(msg, type = "info") {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type === "ok" ? "toast-ok" : type === "err" ? "toast-err" : ""}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transform = "translateY(6px)";
    el.style.transition = "all 0.2s ease";
    setTimeout(() => el.remove(), 220);
  }, 3000);
}

function getEffectiveRegime() {
  const meta = state.dashboard?.meta;
  const realLight = meta?.marketLight || "yellow";
  const light = state.lightOverride === "real" ? realLight : state.lightOverride;
  const presets = {
    green: { light: "green", icon: "🟢", label: "进攻市", maxPos: 70 },
    yellow: { light: "yellow", icon: "🟡", label: "震荡市", maxPos: 30 },
    red: { light: "red", icon: "🔴", label: "防守市", maxPos: 0 },
  };
  return presets[light] || presets.yellow;
}

// ========== 顶部定调条与实盘状态条 ==========
function renderTopbar() {
  const dash = state.dashboard;
  if (!dash) return;

  const regime = getEffectiveRegime();
  const focusCnt = regime.light === "red" ? 0 : (dash.focusStocks || []).length;
  const alertCnt = dash.alerts?.totalCount || 0;

  const bannerEl = document.getElementById("regime-banner");
  bannerEl.className = `regime-banner light-${regime.light} clickable-banner`;
  bannerEl.innerHTML = `<span class="regime-text">${regime.icon} ${regime.label} · 仓位 ≤ ${regime.maxPos}% · 焦点股 ${focusCnt} 只 · 警报 ${alertCnt} 条</span><span class="chevron">▾</span>`;
  document.getElementById("regime-popover").innerHTML = renderRegimePopover(dash.meta);

  document.getElementById("offline-badge").classList.toggle("hidden", !isOfflineMode());

  const sources = dash.meta?.dataSources || [];
  const levels = sources.map((s) => s.level);
  let worst = "ok";
  if (levels.includes("failed")) worst = "failed";
  else if (levels.includes("degraded")) worst = "degraded";
  else if (levels.includes("minor")) worst = "minor";

  const okCount = sources.filter((s) => s.level === "ok").length;
  const capsuleDot = document.querySelector("#health-capsule .health-dot");
  capsuleDot.className = `health-dot ${worst}`;
  const labelMap = { ok: "数据源健康", minor: "轻度缺失", degraded: "数据源降级", failed: "数据源异常" };
  document.getElementById("health-capsule-text").textContent = `${labelMap[worst]} ${okCount}/${sources.length || 4}`;
  document.getElementById("health-popover").innerHTML = renderHealthPopover(sources, dash.meta?.universeCount);

  const isLive = Boolean(dash.meta?.isRealtimeConnected);
  const livePill = document.getElementById("live-status-pill");
  livePill.classList.toggle("offline", !isLive);
  document.getElementById("live-status-text").textContent = isLive
    ? `实盘实时行情 · 股池 ${dash.meta?.universeCount || 0} 只`
    : (dash.meta?.dataSourceMode === "live" ? "实盘收盘数据" : "离线模拟模式");

  const sess = dash.meta?.marketSession || { isTrading: false, sessionLabel: "已收盘" };
  const sessEl = document.getElementById("session-badge");
  sessEl.textContent = sess.sessionLabel;
  sessEl.classList.toggle("trading", Boolean(sess.isTrading));
  document.getElementById("auto-rt-text").textContent = sess.isTrading ? "盘中30s刷新" : "休市暂停轮询";

  renderTickerIndices(dash.meta?.indices || {}, dash.meta?.quoteTime || dash.meta?.tradeDate || "--");
}

function renderTickerIndices(idxObj, quoteTime) {
  const hs = idxObj.hs300;
  const csi = idxObj.csi1000;
  const hsHtml = hs
    ? `<span>沪深300 <strong class="${pctClass(hs.changePct)}">${Number(hs.price).toFixed(2)} (${fmtSignedPct(hs.changePct)})</strong></span>`
    : "<span>沪深300 --</span>";
  const csiHtml = csi
    ? `<span>中证1000 <strong class="${pctClass(csi.changePct)}">${Number(csi.price).toFixed(2)} (${fmtSignedPct(csi.changePct)})</strong></span>`
    : "<span>中证1000 --</span>";
  document.getElementById("ticker-indices").innerHTML = `${hsHtml} <span style="color:var(--border-strong);">|</span> ${csiHtml}`;
  document.getElementById("ticker-quote-time").textContent = `最新报价 ${quoteTime}`;
}

function patchRealtimeQuotesDom(rtPayload) {
  if (!rtPayload || !rtPayload.quotes) return;
  const qMap = rtPayload.quotes;
  renderTickerIndices(
    { hs300: qMap["000300.SH"], csi1000: qMap["000852.SH"] },
    rtPayload.quoteTime || "--"
  );
  if (rtPayload.marketSession) {
    const sessEl = document.getElementById("session-badge");
    sessEl.textContent = rtPayload.marketSession.sessionLabel;
    sessEl.classList.toggle("trading", Boolean(rtPayload.marketSession.isTrading));
  }
  document.querySelectorAll("[data-rt-code]").forEach((el) => {
    const code = el.dataset.rtCode;
    const q = qMap[code];
    if (!q || !q.price) return;
    const priceEl = el.querySelector(".js-rt-price");
    const chgEl = el.querySelector(".js-rt-chg");
    if (priceEl) {
      priceEl.textContent = fmtRmb(q.price);
      if (priceEl.classList.contains("stock-price")) {
        priceEl.className = `stock-price js-rt-price ${pctClass(q.changePct)}`;
      }
    }
    if (chgEl) {
      chgEl.textContent = fmtSignedPct(q.changePct);
      chgEl.className = `stock-chg js-rt-chg ${pctClass(q.changePct)}`;
    }
  });
}

// ========== 视图 1: 今日决策 ==========
function switchHoldingTab(tabName) {
  state.holdingTab = tabName;
  document.querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.holdingTab === tabName);
  });
  document.getElementById("pane-personal-holdings").classList.toggle("active", tabName === "personal");
  document.getElementById("pane-strategy-holdings").classList.toggle("active", tabName === "strategy");
}

function renderDecisionView() {
  const dash = state.dashboard;
  if (!dash) return;

  const regime = getEffectiveRegime();
  const isRedLocked = regime.light === "red";

  document.getElementById("red-defense-banner").classList.toggle("hidden", !isRedLocked);
  const sigDateNote = dash.meta.isFallbackSignalDate
    ? `最近一期信号 ${dash.meta.signalDate}（当日红灯暂停新开仓）`
    : `交易日 ${dash.meta.tradeDate}`;
  document.getElementById("decision-meta-sub").textContent =
    `${sigDateNote} · 主策略 ${dash.meta.activeVersionId}`;
  document.getElementById("all-s-count").textContent = String(dash.allSCandidatesCount || 0);

  const focusList = dash.focusStocks || [];
  document.getElementById("focus-count-badge").textContent = `Top ${focusList.length || 5}`;
  const cardsContainer = document.getElementById("focus-cards-container");
  cardsContainer.innerHTML = focusList.length
    ? focusList.map((s) => renderFocusCard(s, isRedLocked)).join("")
    : `<div class="panel empty-state">当日暂无满足 S 档趋势漏斗的焦点标的</div>`;

  // 警报区
  const totalAlerts = dash.alerts?.totalCount || 0;
  document.getElementById("alert-total-pill").textContent = `${totalAlerts} 条`;
  document.getElementById("take-profit-alerts").innerHTML = renderAlertCards(
    dash.alerts?.takeProfit || [],
    "take_profit"
  );
  document.getElementById("stop-loss-alerts").innerHTML = renderAlertCards(
    dash.alerts?.stopLoss || [],
    "stop_loss"
  );

  // 右侧双持仓分段面板
  const personal = dash.personalPositions || [];
  const personalHoldingCnt = personal.filter((p) => p.status === "holding").length;
  document.getElementById("personal-count").textContent = String(personalHoldingCnt);
  const sumStrip = document.getElementById("personal-summary-strip");
  const sumHtml = renderPersonalSummary(personal);
  sumStrip.innerHTML = sumHtml;
  sumStrip.classList.toggle("hidden", !sumHtml);
  document.getElementById("personal-positions-body").innerHTML = renderPersonalPositions(personal);

  const holdings = dash.activeHoldings || [];
  document.getElementById("holdings-count").textContent = String(holdings.length);
  document.getElementById("active-holdings-body").innerHTML = renderActiveHoldings(holdings);

  if (!state.holdingTabUserPicked) {
    switchHoldingTab(personalHoldingCnt > 0 ? "personal" : "strategy");
  } else {
    switchHoldingTab(state.holdingTab);
  }
}

// ========== 视图 2: 策略体检室 ==========
function renderLabView() {
  const lab = state.lab;
  if (!lab) return;

  document.getElementById("lab-kpi-grid").innerHTML = renderLabKpis(lab.activeVersion);
  document.getElementById("racing-compare-body").innerHTML = renderRacingCompare(
    lab.activeVersion,
    lab.shadowVersion
  );
  document.getElementById("diagnosis-card").innerHTML = renderDiagnosisCard(lab.diagnosis);
  renderLedgerTable();

  if (state.activeTab === "lab") {
    renderEquityChart(
      document.getElementById("equity-chart"),
      lab.equityCurve || {},
      lab.activeVersion?.name || "主策略",
      lab.shadowVersion?.name || null
    );
  }
}

function renderLedgerTable() {
  const rows = [...(state.lab?.ledgerHistory || [])];
  const kw = state.ledgerSearch.trim().toLowerCase();

  const filtered = rows.filter((r) => {
    if (state.ledgerFilter !== "all" && r.status !== state.ledgerFilter) return false;
    if (kw && !r.stockName.toLowerCase().includes(kw) && !r.tsCode.toLowerCase().includes(kw)) return false;
    return true;
  });

  const k = state.ledgerSortKey;
  const dir = state.ledgerSortDir === "asc" ? 1 : -1;
  filtered.sort((a, b) => {
    if (k === "entryDate") return a.entryDate.localeCompare(b.entryDate) * dir;
    return (Number(a[k] || 0) - Number(b[k] || 0)) * dir;
  });

  document.querySelectorAll("#ledger-table th.sortable").forEach((th) => {
    const ind = th.querySelector(".sort-ind");
    if (th.dataset.sort === k) {
      ind.textContent = state.ledgerSortDir === "asc" ? "▲" : "▼";
    } else {
      ind.textContent = "";
    }
  });

  document.getElementById("ledger-tbody").innerHTML = renderLedgerRows(filtered);
}

// ========== 弹窗与业务表单 ==========
function openModal(title, subtitle, bodyHtml) {
  document.getElementById("modal-title").textContent = title;
  document.getElementById("modal-subtitle").textContent = subtitle || "";
  document.getElementById("modal-body").innerHTML = bodyHtml;
  document.getElementById("modal-backdrop").classList.remove("hidden");
}

function closeModal() {
  document.getElementById("modal-backdrop").classList.add("hidden");
}

async function handleOpenCandidatesModal() {
  openModal("全量 S 档趋势候选池", "正在拉取全量打分列表...", `<div class="empty-state">加载中...</div>`);
  try {
    const data = await fetchCandidates();
    openModal(
      `全量 S 档趋势候选池（共 ${data.total} 只）`,
      `信号日 ${data.tradeDate} · 点击任意标的查看增强日K线与成交量`,
      renderCandidatesModalContent(data)
    );
  } catch (err) {
    openModal("全量 S 档候选池", "加载失败", `<div class="empty-state">${err.message}</div>`);
  }
}

async function handleOpenKlineModal(tsCode, stockName) {
  openModal(`${stockName} (${tsCode}) — 前复权日K线与成交量`, "加载中...", `<div class="empty-state">加载中...</div>`);
  try {
    const data = await fetchStockKline(tsCode, 60);
    const sig = data.signal;
    const hold = data.holding;
    const cells = [];
    if (hold) {
      cells.push(`<div class="playbook-cell"><span class="playbook-label">持仓成本 (${hold.buyDate})</span><span class="playbook-value num" style="color:var(--purple);">${fmtRmb(hold.costPrice)}</span></div>`);
      cells.push(`<div class="playbook-cell"><span class="playbook-label">硬止损防线</span><span class="playbook-value num down">${fmtRmb(hold.stopLossPrice)}</span></div>`);
    } else if (sig) {
      cells.push(`<div class="playbook-cell"><span class="playbook-label">参考买点 (人民币)</span><span class="playbook-value num">${fmtRmb(sig.refBuyLow)} ~ ${fmtRmb(sig.refBuyHigh)}</span></div>`);
      cells.push(`<div class="playbook-cell"><span class="playbook-label">硬止损位 (元)</span><span class="playbook-value num down">${fmtRmb(sig.stopLossPrice)} (-${sig.stopLossPct.toFixed(1)}%)</span></div>`);
    }
    if (sig && sig.refBoxLow != null) {
      cells.push(`<div class="playbook-cell"><span class="playbook-label">30日横盘箱体</span><span class="playbook-value num">${fmtRmb(sig.refBoxLow)} ~ ${fmtRmb(sig.refBoxHigh)}</span></div>`);
    }
    const summaryHtml = cells.length ? `<div class="playbook-grid" style="margin-bottom:12px;">${cells.join("")}</div>` : "";
    openModal(
      `${data.stockName} (${data.tsCode})`,
      `${data.industry || "A股"} · 近 60 个交易日前复权(qfq) 日K + MA10/20/60 + 成交额`,
      `${summaryHtml}<div id="modal-kline-chart" class="kline-chart-box"></div>`
    );
    renderKlineChart(document.getElementById("modal-kline-chart"), data);
  } catch (err) {
    openModal(`${stockName} (${tsCode})`, "加载失败", `<div class="empty-state">无法获取 K 线：${err.message}</div>`);
  }
}

function openAddPositionModal() {
  openModal(
    "录入我的实盘持仓",
    "独立记录您的真实成交价、股数与硬止损线，不污染策略体检室客观统计",
    `
      <form id="form-add-pos">
        <div class="form-grid">
          <div class="form-field">
            <label>A股代码 *</label>
            <input name="ts_code" required placeholder="例如 300394 或 600519.SH" />
          </div>
          <div class="form-field">
            <label>股票名称 (留空自动获取)</label>
            <input name="stock_name" placeholder="可选" />
          </div>
          <div class="form-field">
            <label>买入成本价 ¥ (留空取最新价)</label>
            <input name="cost_price" type="number" step="0.01" placeholder="例如 129.70" />
          </div>
          <div class="form-field">
            <label>持股数 (股)</label>
            <input name="shares" type="number" step="100" value="100" required />
          </div>
          <div class="form-field">
            <label>硬止损价 ¥ (留空按成本 -7%)</label>
            <input name="stop_loss_price" type="number" step="0.01" placeholder="可选" />
          </div>
          <div class="form-field">
            <label>备注</label>
            <input name="notes" placeholder="例如 回踩MA20建仓" />
          </div>
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-outline" id="btn-modal-cancel">取消</button>
          <button type="submit" class="btn btn-primary">确认录入</button>
        </div>
      </form>
    `
  );
  document.getElementById("btn-modal-cancel").addEventListener("click", closeModal);
  document.getElementById("form-add-pos").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const res = await postCreatePosition({
        ts_code: fd.get("ts_code"),
        stock_name: fd.get("stock_name") || null,
        cost_price: fd.get("cost_price") ? Number(fd.get("cost_price")) : null,
        shares: Number(fd.get("shares") || 100),
        stop_loss_price: fd.get("stop_loss_price") ? Number(fd.get("stop_loss_price")) : null,
        notes: fd.get("notes") || "",
      });
      closeModal();
      state.holdingTabUserPicked = true;
      state.holdingTab = "personal";
      showToast(res.message, "ok");
      await loadAllData(true);
    } catch (err) {
      showToast(`录入失败：${err.message}`, "err");
    }
  });
}

function openEditPositionModal(pos) {
  openModal(
    `编辑个人持仓 — ${pos.stockName} (${pos.tsCode})`,
    "调整您的实际成本价、持股数与硬止损防线",
    `
      <form id="form-edit-pos">
        <div class="form-grid">
          <div class="form-field">
            <label>成本价 (¥)</label>
            <input name="cost_price" type="number" step="0.01" value="${pos.costPrice}" required />
          </div>
          <div class="form-field">
            <label>持股数 (股)</label>
            <input name="shares" type="number" step="100" value="${pos.shares}" required />
          </div>
          <div class="form-field">
            <label>硬止损价 (¥)</label>
            <input name="stop_loss_price" type="number" step="0.01" value="${pos.stopLossPrice}" required />
          </div>
          <div class="form-field">
            <label>备注</label>
            <input name="notes" value="${pos.notes || ""}" />
          </div>
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-outline" id="btn-modal-cancel">取消</button>
          <button type="submit" class="btn btn-primary">保存修改</button>
        </div>
      </form>
    `
  );
  document.getElementById("btn-modal-cancel").addEventListener("click", closeModal);
  document.getElementById("form-edit-pos").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const res = await patchUpdatePosition(pos.positionId, {
        cost_price: Number(fd.get("cost_price")),
        shares: Number(fd.get("shares")),
        stop_loss_price: Number(fd.get("stop_loss_price")),
        notes: fd.get("notes") || "",
      });
      closeModal();
      showToast(res.message, "ok");
      await loadAllData(false);
    } catch (err) {
      showToast(`更新失败：${err.message}`, "err");
    }
  });
}

function openAddWatchlistModal() {
  openModal(
    "扩展自定义监控股池",
    "添加任意沪深 A 股至活跃扫描池，立即拉取近 165 日前复权 K 线参与每日趋势漏斗",
    `
      <form id="form-add-watch">
        <div class="form-grid">
          <div class="form-field">
            <label>A股代码 *</label>
            <input name="ts_code" required placeholder="例如 002594 或 688981.SH" />
          </div>
          <div class="form-field">
            <label>所属行业标签</label>
            <input name="industry" value="自选重点" />
          </div>
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-outline" id="btn-modal-cancel">取消</button>
          <button type="submit" class="btn btn-primary">拉取日线并加入</button>
        </div>
      </form>
    `
  );
  document.getElementById("btn-modal-cancel").addEventListener("click", closeModal);
  document.getElementById("form-add-watch").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const res = await postAddWatchlist({
        ts_code: fd.get("ts_code"),
        industry: fd.get("industry") || "自选重点",
      });
      closeModal();
      showToast(res.message, "ok");
      await loadAllData(false);
    } catch (err) {
      showToast(`添加失败：${err.message}`, "err");
    }
  });
}

function openCreateShadowModal() {
  const p = state.lab?.activeVersion?.params || {};
  openModal(
    "新建自定义影子策略并自动历史赛马",
    "提交后将自动基于本地近 45 日真实行情补算影子策略曲线与指标，与主策略并行对比",
    `
      <form id="form-create-shadow">
        <div class="form-grid">
          <div class="form-field full">
            <label>影子策略名称</label>
            <input name="name" placeholder="例如：高RPS紧回踩变体 v0.9b" />
          </div>
          <div class="form-field">
            <label>RPS 门槛 (60~99)</label>
            <input name="rps_min" type="number" step="0.5" value="${p.rps_min ?? 86}" required />
          </div>
          <div class="form-field">
            <label>S 档最低趋势分 (60~98)</label>
            <input name="min_score" type="number" step="0.5" value="${p.min_score ?? 81}" required />
          </div>
          <div class="form-field">
            <label>硬止损比例 (%)</label>
            <input name="stop_loss_pct" type="number" step="0.5" value="${((p.stop_loss_pct ?? 0.08) * 100).toFixed(1)}" required />
          </div>
          <div class="form-field">
            <label>过热止盈乖离 MA20 (%)</label>
            <input name="overheat_bias" type="number" step="1" value="${((p.overheat_bias ?? 0.15) * 100).toFixed(0)}" required />
          </div>
          <div class="form-field">
            <label>回踩最大偏离度 (%)</label>
            <input name="pullback_bias_max" type="number" step="0.5" value="${((p.pullback_bias_max ?? 0.025) * 100).toFixed(1)}" required />
          </div>
          <div class="form-field">
            <label>余仓移动止盈回撤 (%)</label>
            <input name="trailing_stop_pct" type="number" step="0.5" value="${((p.trailing_stop_pct ?? 0.075) * 100).toFixed(1)}" required />
          </div>
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-outline" id="btn-modal-cancel">取消</button>
          <button type="submit" class="btn btn-primary" id="btn-shadow-submit">创建并回放赛马</button>
        </div>
      </form>
    `
  );
  document.getElementById("btn-modal-cancel").addEventListener("click", closeModal);
  document.getElementById("form-create-shadow").addEventListener("submit", async (e) => {
    e.preventDefault();
    const submitBtn = document.getElementById("btn-shadow-submit");
    submitBtn.disabled = true;
    submitBtn.textContent = "回放计算中...";
    const fd = new FormData(e.target);
    try {
      const res = await postCreateShadowStrategy({
        name: fd.get("name") || null,
        rps_min: Number(fd.get("rps_min")),
        min_score: Number(fd.get("min_score")),
        stop_loss_pct: Number(fd.get("stop_loss_pct")) / 100.0,
        overheat_bias: Number(fd.get("overheat_bias")) / 100.0,
        pullback_bias_max: Number(fd.get("pullback_bias_max")) / 100.0,
        trailing_stop_pct: Number(fd.get("trailing_stop_pct")) / 100.0,
        from_diagnosis: false,
      });
      closeModal();
      showToast(res.message, "ok");
      await loadAllData(false);
    } catch (err) {
      showToast(`创建失败：${err.message}`, "err");
      submitBtn.disabled = false;
      submitBtn.textContent = "创建并回放赛马";
    }
  });
}

// ========== 数据加载与核心动作 ==========
async function loadAllData(forceRt = false) {
  const [dash, lab] = await Promise.all([fetchDashboard(forceRt), fetchStrategyLab()]);
  state.dashboard = dash;
  state.lab = lab;
  renderTopbar();
  renderDecisionView();
  renderLabView();
}

async function handleRefreshRealtime() {
  const btn = document.getElementById("btn-refresh-rt");
  btn.disabled = true;
  btn.innerHTML = `<span class="btn-icon">⟳</span> 刷新中...`;
  try {
    state.dashboard = await fetchDashboard(true);
    renderTopbar();
    renderDecisionView();
    showToast(`已刷新实盘最新报价（${state.dashboard?.meta?.quoteTime || ""}）`, "ok");
  } catch (err) {
    showToast(`刷新实时价失败：${err.message}`, "err");
  } finally {
    btn.disabled = false;
    btn.innerHTML = `<span class="btn-icon">⟳</span> 刷新实时价`;
  }
}

async function handleSyncRealData() {
  const btn = document.getElementById("btn-sync-real");
  btn.disabled = true;
  btn.innerHTML = `<span class="btn-icon">⬇</span> 补齐中...`;
  try {
    const res = await postSyncRealData(false);
    showToast(res.message || "已完成断点增量同步", "ok");
    await loadAllData(true);
  } catch (err) {
    showToast(`同步失败：${err.message}`, "err");
  } finally {
    btn.disabled = false;
    btn.innerHTML = `<span class="btn-icon">⬇</span> 同步盘后日线`;
  }
}

async function handleCreateShadowFromDiagnosis() {
  const btn = document.getElementById("btn-shadow-from-diag");
  btn.disabled = true;
  btn.textContent = "⚡ 回放生成中...";
  try {
    const res = await postCreateShadowStrategy({ from_diagnosis: true });
    showToast(res.message, "ok");
    await loadAllData(false);
  } catch (err) {
    showToast(`生成影子策略失败：${err.message}`, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "⚡ 按归因建议生成影子";
  }
}

async function handleAddTracking(signalId, btnEl) {
  if (btnEl) btnEl.disabled = true;
  try {
    const res = await postAddTracking(Number(signalId));
    state.holdingTabUserPicked = true;
    state.holdingTab = "personal";
    showToast(res.message || "已加入个人实盘持仓", "ok");
    await loadAllData(false);
  } catch (err) {
    showToast(`加入失败：${err.message}`, "err");
    if (btnEl) btnEl.disabled = false;
  }
}

async function handlePromoteStrategy(shadowId) {
  const ok = window.confirm(
    `确认将影子策略 [${shadowId}] 切换并固化为新的主策略吗？\n原主策略将归档保留历史记录。`
  );
  if (!ok) return;
  try {
    const res = await postPromoteStrategy(shadowId);
    showToast(res.message || "已成功切换并固化新主策略！", "ok");
    await loadAllData(false);
  } catch (err) {
    showToast(`切换策略失败：${err.message}`, "err");
  }
}

function switchMainTab(target) {
  state.activeTab = target;
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === target);
    b.setAttribute("aria-selected", String(b.dataset.tab === target));
  });
  document.getElementById("view-decision").classList.toggle("active", target === "decision");
  document.getElementById("view-lab").classList.toggle("active", target === "lab");
  if (target === "lab") renderLabView();
}

// ========== 事件绑定 ==========
function bindEvents() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchMainTab(btn.dataset.tab));
  });

  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.holdingTabUserPicked = true;
      switchHoldingTab(btn.dataset.holdingTab);
    });
  });

  document.querySelectorAll(".light-switch-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.lightOverride = btn.dataset.light;
      document.querySelectorAll(".light-switch-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.light === state.lightOverride);
      });
      renderTopbar();
      renderDecisionView();
    });
  });

  const regimeBtn = document.getElementById("regime-banner");
  const regimePop = document.getElementById("regime-popover");
  const healthBtn = document.getElementById("health-capsule");
  const healthPop = document.getElementById("health-popover");

  regimeBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    healthPop.classList.add("hidden");
    regimePop.classList.toggle("hidden");
  });
  healthBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    regimePop.classList.add("hidden");
    const isHidden = healthPop.classList.toggle("hidden");
    healthBtn.setAttribute("aria-expanded", String(!isHidden));
  });
  document.addEventListener("click", (e) => {
    if (!regimePop.contains(e.target) && !regimeBtn.contains(e.target)) {
      regimePop.classList.add("hidden");
    }
    if (!healthPop.contains(e.target) && !healthBtn.contains(e.target)) {
      healthPop.classList.add("hidden");
      healthBtn.setAttribute("aria-expanded", "false");
    }
  });

  document.getElementById("btn-view-all-s").addEventListener("click", handleOpenCandidatesModal);
  document.getElementById("btn-add-position").addEventListener("click", openAddPositionModal);
  document.getElementById("btn-add-watchlist").addEventListener("click", openAddWatchlistModal);
  document.getElementById("btn-refresh-rt").addEventListener("click", handleRefreshRealtime);
  document.getElementById("btn-sync-real").addEventListener("click", handleSyncRealData);
  document.getElementById("btn-shadow-from-diag").addEventListener("click", handleCreateShadowFromDiagnosis);
  document.getElementById("btn-shadow-custom").addEventListener("click", openCreateShadowModal);
  document.getElementById("btn-export-csv").addEventListener("click", () => {
    window.location.href = getLedgerExportUrl(state.ledgerFilter);
  });

  // 交易时段感知 30s 无闪屏局部刷新
  document.getElementById("chk-auto-rt").addEventListener("change", (e) => {
    state.autoRefreshRt = Boolean(e.target.checked);
  });
  setInterval(() => {
    const isTrading = Boolean(state.dashboard?.meta?.marketSession?.isTrading);
    if (state.autoRefreshRt && isTrading && !document.hidden) {
      fetchRealtimeQuotes(true)
        .then((rt) => patchRealtimeQuotesDom(rt))
        .catch(() => {});
    }
  }, 30000);

  // 关闭弹窗 & 键盘快捷键 (1/2 切视图, R 刷新实时价, Esc 关闭弹窗/浮层)
  document.getElementById("modal-close-btn").addEventListener("click", closeModal);
  document.getElementById("modal-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "modal-backdrop") closeModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeModal();
      regimePop.classList.add("hidden");
      healthPop.classList.add("hidden");
      return;
    }
    const tag = (e.target?.tagName || "").toUpperCase();
    if (tag === "INPUT" || tag === "TEXTAREA" || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "1") switchMainTab("decision");
    else if (e.key === "2") switchMainTab("lab");
    else if (e.key.toLowerCase() === "r") handleRefreshRealtime();
  });

  // 台账筛选、搜索与表头排序
  document.querySelectorAll("#ledger-filter-tabs .filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.ledgerFilter = pill.dataset.status;
      document.querySelectorAll("#ledger-filter-tabs .filter-pill").forEach((p) => {
        p.classList.toggle("active", p.dataset.status === state.ledgerFilter);
      });
      renderLedgerTable();
    });
  });

  document.getElementById("ledger-search-input").addEventListener("input", (e) => {
    state.ledgerSearch = e.target.value || "";
    renderLedgerTable();
  });

  document.querySelectorAll("#ledger-table th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const k = th.dataset.sort;
      if (state.ledgerSortKey === k) {
        state.ledgerSortDir = state.ledgerSortDir === "desc" ? "asc" : "desc";
      } else {
        state.ledgerSortKey = k;
        state.ledgerSortDir = "desc";
      }
      renderLedgerTable();
    });
  });

  // 全局事件委托
  document.body.addEventListener("click", async (e) => {
    const trackBtn = e.target.closest(".btn-track-add");
    if (trackBtn && !trackBtn.disabled) {
      handleAddTracking(trackBtn.dataset.signalId, trackBtn);
      return;
    }
    const editPosBtn = e.target.closest(".btn-pos-edit");
    if (editPosBtn) {
      e.stopPropagation();
      const pid = Number(editPosBtn.dataset.posId);
      const pos = (state.dashboard?.personalPositions || []).find((x) => x.positionId === pid);
      if (pos) openEditPositionModal(pos);
      return;
    }
    const closePosBtn = e.target.closest(".btn-pos-close");
    if (closePosBtn) {
      e.stopPropagation();
      const pid = Number(closePosBtn.dataset.posId);
      const pos = (state.dashboard?.personalPositions || []).find((x) => x.positionId === pid);
      if (!pos) return;
      const input = window.prompt(
        `平仓 ${pos.stockName}，请输入实际卖出价（留空默认现价 ¥${pos.currentPrice.toFixed(2)}）：`,
        pos.currentPrice.toFixed(2)
      );
      if (input === null) return;
      try {
        const res = await postClosePosition(pid, { sell_price: input ? Number(input) : null });
        showToast(res.message, "ok");
        await loadAllData(false);
      } catch (err) {
        showToast(`平仓失败：${err.message}`, "err");
      }
      return;
    }
    const delPosBtn = e.target.closest(".btn-pos-del");
    if (delPosBtn) {
      e.stopPropagation();
      const pid = Number(delPosBtn.dataset.posId);
      if (!window.confirm("确认移除该个人持仓记录吗？")) return;
      try {
        const res = await deletePosition(pid);
        showToast(res.message, "ok");
        await loadAllData(false);
      } catch (err) {
        showToast(`移除失败：${err.message}`, "err");
      }
      return;
    }
    const klineBtn = e.target.closest(".btn-kline-open");
    if (klineBtn) {
      handleOpenKlineModal(klineBtn.dataset.tsCode, klineBtn.dataset.stockName);
      return;
    }
    const promoteBtn = e.target.closest("#btn-promote-shadow");
    if (promoteBtn && !promoteBtn.disabled) {
      handlePromoteStrategy(promoteBtn.dataset.shadowId);
    }
  });
}

bindEvents();
loadAllData();
