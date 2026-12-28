// UI 组件渲染函数与 ECharts 图表封装（美学增强 + 价格可视化标尺）

export function fmtRmb(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
  return `¥${Number(val).toFixed(2)}`;
}

export function fmtSignedPct(val, digits = 2) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
  const num = Number(val);
  const sign = num > 0 ? "+" : "";
  return `${sign}${num.toFixed(digits)}%`;
}

export function pctClass(val) {
  const num = Number(val || 0);
  if (num > 0) return "up";
  if (num < 0) return "down";
  return "flat";
}

export function verifyBadgeHtml(status) {
  const map = {
    verified: { text: "已验证固化", cls: "pill-verified" },
    pending: { text: "待验证", cls: "pill-pending" },
    need_iterate: { text: "需迭代", cls: "pill-iterate" },
    falsified: { text: "已证伪", cls: "pill-falsified" },
  };
  const item = map[status] || { text: status || "待验证", cls: "pill-pending" };
  return `<span class="pill ${item.cls}">${item.text}</span>`;
}

export function statusTagHtml(status) {
  const map = {
    holding: { text: "持仓中", cls: "holding" },
    take_profit: { text: "过热止盈", cls: "take_profit" },
    stop_loss: { text: "破位止损", cls: "stop_loss" },
    expired: { text: "到期结算", cls: "expired" },
  };
  const item = map[status] || { text: status, cls: "expired" };
  return `<span class="status-tag ${item.cls}">${item.text}</span>`;
}

export function renderRegimePopover(meta) {
  const d = meta?.regimeDetail || {};
  const hsBias = Number(d.hs300BiasMa20 || 0);
  const csiBias = Number(d.csi1000BiasMa20 || 0);
  const totalYi = Number(d.totalMarketAmountYi || 0);
  const avgYi = Number(d.avgMarketAmount20dYi || 0);
  const ratio = Number(d.amountRatio20d || 1);
  const hist = d.history20d || [];

  const barsHtml = hist
    .map(
      (h) =>
        `<div class="light-bar-cell ${h.light}" title="${h.tradeDate} · ${h.label}(≤${h.maxPos}%) · 两市 ${h.totalAmtYi}亿"></div>`
    )
    .join("");

  return `
    <div class="health-popover-title">
      <span>大盘定调体检下钻</span>
      <span style="font-weight:500;color:var(--text-muted);font-size:11px;">${meta?.tradeDate || ""}</span>
    </div>
    <div class="regime-kv-grid num">
      <div class="regime-kv">
        <div class="regime-kv-label">沪深300 距 MA20</div>
        <div class="regime-kv-val ${pctClass(hsBias)}">${fmtSignedPct(hsBias)}</div>
      </div>
      <div class="regime-kv">
        <div class="regime-kv-label">中证1000 距 MA20</div>
        <div class="regime-kv-val ${pctClass(csiBias)}">${fmtSignedPct(csiBias)}</div>
      </div>
      <div class="regime-kv">
        <div class="regime-kv-label">两市真实成交额</div>
        <div class="regime-kv-val">${totalYi > 0 ? `${totalYi.toFixed(0)} 亿` : "--"}</div>
      </div>
      <div class="regime-kv">
        <div class="regime-kv-label">较 20 日均额量比</div>
        <div class="regime-kv-val ${ratio >= 0.98 ? "up" : "down"}">${ratio.toFixed(2)}x <span style="font-size:11px;font-weight:400;color:var(--text-muted);">(均${avgYi.toFixed(0)}亿)</span></div>
      </div>
    </div>
    <div style="font-size:11px;color:var(--text-muted);display:flex;justify-content:space-between;">
      <span>近 ${hist.length} 日仓位灯演变（悬停查看每日成交额）</span>
      <span>绿进攻 / 黄震荡 / 红防守</span>
    </div>
    <div class="light-timeline">${barsHtml || '<span style="font-size:11px;color:var(--text-muted);">暂无历史</span>'}</div>
  `;
}

export function renderHealthPopover(dataSources, universeCount) {
  if (!dataSources || !dataSources.length) {
    return `<div class="empty-state">暂无数据源体检记录</div>`;
  }
  const levelLabel = { ok: "正常", minor: "轻微缺失", degraded: "降级", failed: "异常中止" };
  const rows = dataSources
    .map(
      (ds) => `
      <div class="health-item">
        <div>
          <div style="font-weight:600;color:var(--text-main);">${ds.label || ds.source}</div>
          <div style="color:var(--text-muted);font-size:11px;">
            坏行占比 <span class="num">${Number(ds.bad_ratio_pct || 0).toFixed(2)}%</span>
            · 共 <span class="num">${ds.total_rows ?? 0}</span> 行
          </div>
        </div>
        <span class="health-level-tag ${ds.level || "ok"}">${levelLabel[ds.level] || ds.level}</span>
      </div>`
    )
    .join("");
  return `
    <div class="health-popover-title">
      <span>盘后数据源四档健康度</span>
      <span style="font-weight:500;color:var(--text-muted);font-size:11px;">活跃股池 ${universeCount || 0} 只</span>
    </div>
    ${rows}
  `;
}

function renderPriceRuler(stock) {
  const stop = Number(stock.stopLossPrice);
  const buyL = Number(stock.refBuyLow);
  const buyH = Number(stock.refBuyHigh);
  const now = Number(stock.latestPrice);
  const boxL = stock.refBoxLow != null ? Number(stock.refBoxLow) : stop * 0.97;
  const boxH = stock.refBoxHigh != null ? Number(stock.refBoxHigh) : buyH * 1.04;

  const minP = Math.min(stop, buyL, now, boxL) * 0.985;
  const maxP = Math.max(stop, buyH, now, boxH) * 1.015;
  const span = Math.max(maxP - minP, 0.01);
  const pos = (v) => Math.max(1, Math.min(99, ((v - minP) / span) * 100));

  const stopPct = pos(stop);
  const buyLeft = pos(buyL);
  const buyWidth = Math.max(3, pos(buyH) - buyLeft);
  const nowPct = pos(now);

  return `
    <div class="price-ruler" title="绿色竖线=硬止损，蓝色高亮段=参考买点区间，红圈=当前最新价">
      <div class="ruler-track">
        <div class="ruler-buy-zone" style="left:${buyLeft.toFixed(1)}%;width:${buyWidth.toFixed(1)}%;"></div>
        <div class="ruler-stop-tick" style="left:${stopPct.toFixed(1)}%;"></div>
        <div class="ruler-now-dot" style="left:${nowPct.toFixed(1)}%;"></div>
      </div>
      <div class="ruler-legend num">
        <span>止损 <strong class="down">${fmtRmb(stop)}</strong></span>
        <span>买点区 <strong style="color:var(--blue);">${fmtRmb(buyL)}~${fmtRmb(buyH)}</strong></span>
        <span>现价 <strong>${fmtRmb(now)}</strong></span>
      </div>
    </div>
  `;
}

export function renderFocusCard(stock, isRedLocked) {
  const entryCls = stock.entryType === "breakout" ? "pill-breakout" : "pill-pullback";
  const boxText =
    stock.refBoxLow != null && stock.refBoxHigh != null
      ? `${fmtRmb(stock.refBoxLow)} ~ ${fmtRmb(stock.refBoxHigh)}`
      : "--";

  const reasonsHtml = (stock.reasons || [])
    .map((r) => `<span class="reason-tag">${r}</span>`)
    .join("");

  const rankCls = stock.rank <= 3 ? `rank-${stock.rank}` : "";

  const trackBtnHtml = stock.isTracked
    ? `<button class="btn btn-tracked btn-sm" type="button" disabled>✓ 已在我的持仓</button>`
    : `<button class="btn btn-primary btn-sm btn-track-add" type="button" data-signal-id="${stock.signalId}" ${
        isRedLocked ? "disabled" : ""
      }>+ 加入我的持仓</button>`;

  return `
    <article class="focus-card ${isRedLocked ? "locked" : ""}" data-signal-id="${stock.signalId}" data-ts-code="${stock.tsCode}">
      <div class="focus-card-top">
        <div class="stock-identity">
          <span class="rank-num ${rankCls} num">${stock.rank}</span>
          <span class="stock-name kline-link btn-kline-open" data-ts-code="${stock.tsCode}" data-stock-name="${stock.stockName}">${stock.stockName}</span>
          <span class="stock-code">${stock.tsCode}</span>
          <div class="stock-price-box num" data-rt-code="${stock.tsCode}">
            <span class="stock-price js-rt-price ${pctClass(stock.changePct)}">${fmtRmb(stock.latestPrice)}</span>
            <span class="stock-chg js-rt-chg ${pctClass(stock.changePct)}">${fmtSignedPct(stock.changePct)}</span>
            ${stock.isRealtime ? '<span class="rt-mini-tag">实时</span>' : ""}
          </div>
        </div>
        <div class="card-badges">
          ${isRedLocked ? '<span class="lock-ribbon">🔒 红灯复盘参考</span>' : ""}
          <span class="pill pill-score num">趋势分 ${Number(stock.score).toFixed(1)}</span>
          <span class="pill ${entryCls}">${stock.entryTypeLabel}</span>
          ${verifyBadgeHtml(stock.verifyStatus)}
        </div>
      </div>

      <div class="reasons-row">${reasonsHtml}</div>

      <div class="playbook-grid">
        <div class="playbook-cell">
          <span class="playbook-label">参考买点区间 (人民币 / qfq)</span>
          <span class="playbook-value num">${fmtRmb(stock.refBuyLow)} ~ ${fmtRmb(stock.refBuyHigh)}</span>
          <span class="playbook-sub">T+1 竞价不追一字板</span>
        </div>
        <div class="playbook-cell">
          <span class="playbook-label">硬止损防线 (元)</span>
          <span class="playbook-value num down">${fmtRmb(stock.stopLossPrice)}</span>
          <span class="playbook-sub num">距现价 -${Number(stock.stopLossPct).toFixed(2)}% / 连破MA20</span>
        </div>
        <div class="playbook-cell">
          <span class="playbook-label">近30日横盘参考位 (元)</span>
          <span class="playbook-value num">${boxText}</span>
          <span class="playbook-sub">${stock.industry || "行业龙头"}</span>
        </div>
      </div>

      ${renderPriceRuler(stock)}

      <div class="focus-card-actions">
        <span class="card-foot-note">信号日期 ${stock.tradeDate} · 点击名称或按钮查看 60 日量价K线</span>
        <div class="section-actions">
          <button class="btn btn-outline btn-sm btn-kline-open" type="button" data-ts-code="${stock.tsCode}" data-stock-name="${stock.stockName}">
            查看K线 / 详情
          </button>
          ${trackBtnHtml}
        </div>
      </div>
    </article>
  `;
}

export function renderAlertCards(list, type) {
  if (!list || !list.length) {
    return `<div class="empty-state" style="padding:12px 6px;">暂无${
      type === "take_profit" ? "过热止盈" : "破位止损"
    }警报</div>`;
  }
  const cls = type === "take_profit" ? "take-profit" : "stop-loss";
  return list
    .map(
      (a) => `
      <div class="alert-card ${cls} btn-kline-open" data-ts-code="${a.tsCode}" data-stock-name="${a.stockName}" title="点击查看 ${a.stockName} 日K线与止损位">
        <div class="alert-card-head">
          <div class="alert-stock">
            <span>${a.stockName}</span>
            <span class="stock-code">${a.tsCode}</span>
            ${a.isPersonal ? '<span class="pill pill-pending" style="font-size:10px;padding:0 5px;">个人</span>' : ""}
            ${a.isLiveIntraday ? '<span class="alert-today-tag">盘中实时预警</span>' : (a.isToday ? '<span class="alert-today-tag">今日触发</span>' : "")}
          </div>
          <div class="alert-ret num ${pctClass(a.currentReturn)}">${fmtSignedPct(a.currentReturn)}</div>
        </div>
        <div class="alert-meta num">
          入场 ${a.entryDate} (${fmtRmb(a.entryPrice)}) → 现价 ${fmtRmb(a.currentPrice)} · 持有 ${a.daysHeld} 日 · Alpha ${fmtSignedPct(a.alpha)}
        </div>
        <div class="alert-detail">${a.alertDetail}</div>
      </div>
    `
    )
    .join("");
}

export function renderPersonalSummary(positions) {
  const holding = (positions || []).filter((p) => p.status === "holding");
  if (!holding.length) return "";
  const totalMv = holding.reduce((s, p) => s + Number(p.marketValue || 0), 0);
  const totalCost = holding.reduce((s, p) => s + Number(p.costPrice || 0) * Number(p.shares || 0), 0);
  const totalPnl = totalMv - totalCost;
  const totalPnlPct = totalCost > 0 ? (totalPnl / totalCost) * 100 : 0;
  return `
    <div class="ps-item num">
      <span class="ps-label">个人持仓总市值</span>
      <span class="ps-val">¥${totalMv.toLocaleString("zh-CN", { minimumFractionDigits: 0, maximumFractionDigits: 0 })}</span>
    </div>
    <div class="ps-item num" style="text-align:right;">
      <span class="ps-label">实时浮动盈亏</span>
      <span class="ps-val ${pctClass(totalPnl)}">${totalPnl >= 0 ? "+" : ""}¥${totalPnl.toFixed(0)} (${fmtSignedPct(totalPnlPct)})</span>
    </div>
  `;
}

export function renderPersonalPositions(positions) {
  const holding = (positions || []).filter((p) => p.status === "holding");
  const closed = (positions || []).filter((p) => p.status === "closed").slice(0, 3);
  if (!holding.length && !closed.length) {
    return `
      <div class="empty-guide">
        <div class="empty-guide-icon">📋</div>
        <div class="empty-guide-title">尚未录入个人实盘持仓</div>
        <div class="empty-guide-desc">点击右上角「+ 录入」记录真实成本与止损线，系统将实时监控破位与过热预警，且绝不污染策略回测台账。</div>
      </div>
    `;
  }

  const holdingHtml = holding
    .map(
      (p) => `
      <div class="pos-row" data-pos-id="${p.positionId}" data-rt-code="${p.tsCode}">
        <div class="pos-row-top">
          <div>
            <strong class="kline-link btn-kline-open" data-ts-code="${p.tsCode}" data-stock-name="${p.stockName}">${p.stockName}</strong>
            <span class="stock-code">${p.tsCode}</span>
            <span class="num js-rt-price" style="margin-left:5px;font-weight:700;">${fmtRmb(p.currentPrice)}</span>
          </div>
          <div class="num ${pctClass(p.pnlPct)}" style="font-weight:800;">
            ${fmtSignedPct(p.pnlPct)} (${p.pnlYuan >= 0 ? "+" : ""}${p.pnlYuan.toFixed(0)}元)
          </div>
        </div>
        <div class="pos-row-meta num">
          <span>成本 ${fmtRmb(p.costPrice)} × ${p.shares}股</span>
          <span class="down">硬止损 ${fmtRmb(p.stopLossPrice)}</span>
        </div>
        <div class="pos-row-actions">
          <button class="btn btn-ghost btn-xs btn-kline-open" type="button" data-ts-code="${p.tsCode}" data-stock-name="${p.stockName}">K线</button>
          <button class="btn btn-ghost btn-xs btn-pos-edit" type="button" data-pos-id="${p.positionId}">编辑</button>
          <button class="btn btn-ghost btn-xs btn-pos-close" type="button" data-pos-id="${p.positionId}">平仓</button>
          <button class="btn btn-ghost btn-xs btn-pos-del" type="button" data-pos-id="${p.positionId}">移除</button>
        </div>
      </div>`
    )
    .join("");

  const closedHtml = closed.length
    ? `<div style="margin-top:8px;padding-top:8px;border-top:1px dashed var(--border);font-size:11px;color:var(--text-muted);">最近已平仓 (${closed.length})</div>` +
      closed
        .map(
          (p) => `
        <div class="holding-mini-row" style="opacity:0.75;">
          <div>
            <span class="kline-link btn-kline-open" data-ts-code="${p.tsCode}" data-stock-name="${p.stockName}">${p.stockName}</span>
            <span class="stock-code">${p.sellDate || ""}</span>
          </div>
          <div class="num ${pctClass(p.pnlPct)}" style="font-weight:600;">已平仓 ${fmtSignedPct(p.pnlPct)}</div>
        </div>`
        )
        .join("")
    : "";

  return holdingHtml + closedHtml;
}

export function renderActiveHoldings(holdings) {
  if (!holdings || !holdings.length) {
    return `<div class="empty-state">当前无策略客观在途持仓</div>`;
  }
  return holdings
    .map(
      (h) => `
      <div class="holding-mini-row" data-rt-code="${h.tsCode}">
        <div class="holding-mini-left">
          <div>
            <strong class="kline-link btn-kline-open" data-ts-code="${h.tsCode}" data-stock-name="${h.stockName}">${h.stockName}</strong>
            <span class="stock-code">${h.tsCode}</span>
            <span class="num js-rt-price" style="margin-left:4px;font-weight:700;">${fmtRmb(h.currentPrice)}</span>
            ${h.partialTakeProfit ? '<span class="pill pill-red" style="font-size:10px;padding:0 5px;margin-left:4px;">已分批50%</span>' : ""}
          </div>
          <div class="num" style="color:var(--text-muted);font-size:11px;">
            持有 ${h.daysHeld} 日 · 止损 ${fmtRmb(h.stopLossPrice)}
          </div>
        </div>
        <div class="holding-mini-right num">
          <strong class="${pctClass(h.currentReturn)}">${fmtSignedPct(h.currentReturn)}</strong>
          <span style="color:var(--text-muted);font-size:11px;">Alpha ${fmtSignedPct(h.alpha)}</span>
        </div>
      </div>
    `
    )
    .join("");
}

export function renderLabKpis(active) {
  if (!active) return "";
  const pctProgress = Math.min(100, Math.round((active.settledSamples / Math.max(active.targetSamples, 1)) * 100));
  return `
    <div class="kpi-card">
      <div class="kpi-label">
        <span>主策略验证进度</span>
        ${verifyBadgeHtml(active.verifyStatus)}
      </div>
      <div class="kpi-value num">${active.settledSamples} <span style="font-size:14px;color:var(--text-muted);font-weight:600;">/ ${active.targetSamples} 样本</span></div>
      <div class="progress-bar"><div class="progress-fill" style="width:${pctProgress}%"></div></div>
      <div class="kpi-sub">${active.name}${active.frozenAt ? ` · 已固化` : ""}</div>
    </div>

    <div class="kpi-card kpi-alpha">
      <div class="kpi-label">
        <span>T+20 平均超额 Alpha</span>
        <span style="font-size:11px;">已扣双边 0.18% 成本</span>
      </div>
      <div class="kpi-value num ${pctClass(active.avgAlpha20d)}">${fmtSignedPct(active.avgAlpha20d)}</div>
      <div class="kpi-sub">固化门槛：&gt; +3.00%（相对沪深300）</div>
    </div>

    <div class="kpi-card kpi-mfe">
      <div class="kpi-label">
        <span>MFE / MAE 中位数</span>
        <span style="font-size:11px;">过程浮盈 / 浮亏</span>
      </div>
      <div class="kpi-value num">
        <span class="up">+${Number(active.medianMfe).toFixed(1)}%</span>
        <span style="color:var(--text-muted);font-size:16px;"> / </span>
        <span class="down">${Number(active.medianMae).toFixed(1)}%</span>
      </div>
      <div class="kpi-sub num">止损率 ${Number(active.stopLossRate).toFixed(1)}% · 洗盘率 ${Number(active.washoutRate).toFixed(1)}%</div>
    </div>

    <div class="kpi-card kpi-plr">
      <div class="kpi-label">
        <span>盈亏比 &amp; 胜率</span>
        <span style="font-size:11px;">最大回撤 ${Number(active.maxDrawdown).toFixed(2)}%</span>
      </div>
      <div class="kpi-value num">${Number(active.profitLossRatio).toFixed(2)} <span style="font-size:14px;color:var(--text-muted);font-weight:600;">/ ${Number(active.winRate).toFixed(1)}%</span></div>
      <div class="kpi-sub">固化门槛：盈亏比 ≥ 1.50 · 胜率 ≥ 45%</div>
    </div>
  `;
}

export function renderRacingCompare(active, shadow) {
  if (!shadow) {
    return `
      <div class="empty-guide" style="padding:36px 18px;">
        <div class="empty-guide-icon">🏁</div>
        <div class="empty-guide-title">暂无并行赛马中的影子策略</div>
        <div class="empty-guide-desc">可点击左侧「⚡ 按归因建议生成影子」或「+ 自定义影子策略」开启新一轮自动历史回放赛马。</div>
      </div>
    `;
  }

  const rows = [
    ["策略状态", verifyBadgeHtml(active.verifyStatus), verifyBadgeHtml(shadow.verifyStatus)],
    ["已结算样本", `${active.settledSamples} 笔`, `${shadow.settledSamples} 笔`],
    [
      "T+20 平均 Alpha",
      `<span class="${pctClass(active.avgAlpha20d)}">${fmtSignedPct(active.avgAlpha20d)}</span>`,
      `<strong class="${pctClass(shadow.avgAlpha20d)}">${fmtSignedPct(shadow.avgAlpha20d)}</strong>`,
    ],
    ["胜率", `${active.winRate.toFixed(1)}%`, `<strong>${shadow.winRate.toFixed(1)}%</strong>`],
    ["盈亏比", `${active.profitLossRatio.toFixed(2)}`, `<strong>${shadow.profitLossRatio.toFixed(2)}</strong>`],
    ["最大回撤", `${active.maxDrawdown.toFixed(2)}%`, `<strong>${shadow.maxDrawdown.toFixed(2)}%</strong>`],
    ["止损洗盘率", `${active.washoutRate.toFixed(1)}%`, `<strong>${shadow.washoutRate.toFixed(1)}%</strong>`],
    [
      "硬止损 / 过热阈值",
      `${(Number(active.params.stop_loss_pct || 0.07) * 100).toFixed(1)}% / +${(Number(active.params.overheat_bias || 0.18) * 100).toFixed(0)}%`,
      `${(Number(shadow.params.stop_loss_pct || 0.085) * 100).toFixed(1)}% / +${(Number(shadow.params.overheat_bias || 0.15) * 100).toFixed(0)}%`,
    ],
  ];

  const trs = rows
    .map(([k, v1, v2]) => `<tr><td>${k}</td><td class="num">${v1}</td><td class="num">${v2}</td></tr>`)
    .join("");

  const canPromote = Boolean(shadow.canPromote);
  const hint = canPromote
    ? "影子策略已满 30 样本且 Alpha 更高、回撤更低，满足晋升固化条件！"
    : "晋升条件：影子样本 ≥ 30 笔，且平均 Alpha 高于主策略、最大回撤不高于主策略。";

  return `
    <table class="compare-table">
      <thead>
        <tr>
          <th>指标维度</th>
          <th>主策略</th>
          <th>影子策略</th>
        </tr>
      </thead>
      <tbody>${trs}</tbody>
    </table>
    <div class="promote-box">
      <div class="promote-hint">${hint}</div>
      <button id="btn-promote-shadow" class="btn ${canPromote ? "btn-accent" : "btn-outline"}" type="button"
        data-shadow-id="${shadow.versionId}" ${canPromote ? "" : "disabled"}>
        ${canPromote ? "一键切换并固化新版本" : "暂未满足自动晋升门槛"}
      </button>
    </div>
  `;
}

export function renderDiagnosisCard(diag) {
  if (!diag) {
    return `<div class="empty-state">暂无策略归因诊断报告</div>`;
  }
  const codeLabels = {
    HEALTHY: "健康达标",
    STOP_TIGHT: "止损过紧 / 洗盘偏高",
    EXIT_SLOW: "止盈偏慢 / 利润回吐",
    FACTOR_WEAK: "选股因子动能偏弱",
    TIMING_LOOSE: "买点时机偏宽松",
  };
  return `
    <div class="diag-header">
      <div>
        <h3 style="font-size:15.5px;font-weight:700;">自动归因体检报告</h3>
        <span style="font-size:12px;color:var(--text-muted);">评估日期 ${diag.reportDate} · 基于 ${diag.settledSamples} 笔已结算样本自动诊断</span>
      </div>
      <span class="diag-code-badge ${diag.diagnosisCode}">${diag.diagnosisCode} · ${codeLabels[diag.diagnosisCode] || ""}</span>
    </div>
    <div class="diag-body">
      <div class="diag-box">
        <div class="diag-box-title">诊断现象总结</div>
        <div class="diag-box-text">${diag.summaryText}</div>
      </div>
      <div class="diag-box">
        <div class="diag-box-title">系统迭代建议</div>
        <div class="diag-box-text">${diag.suggestionText}</div>
      </div>
    </div>
    <div class="diag-metrics-row num">
      <span class="diag-chip">浮盈中位数 <strong class="up">+${Number(diag.medianMfe).toFixed(1)}%</strong></span>
      <span class="diag-chip">浮亏中位数 <strong class="down">${Number(diag.medianMae).toFixed(1)}%</strong></span>
      <span class="diag-chip">止损触发率 <strong>${Number(diag.stopLossRate).toFixed(1)}%</strong></span>
      <span class="diag-chip">止损洗盘率(&gt;8%反抽) <strong>${Number(diag.washoutRate).toFixed(1)}%</strong></span>
    </div>
  `;
}

export function renderLedgerRows(rows) {
  if (!rows || !rows.length) {
    return `<tr><td colspan="8" class="empty-state">没有匹配的台账记录</td></tr>`;
  }
  return rows
    .map(
      (r) => `
      <tr>
        <td>
          <strong class="kline-link btn-kline-open" data-ts-code="${r.tsCode}" data-stock-name="${r.stockName}">${r.stockName}</strong>
          <div class="stock-code">${r.tsCode}</div>
        </td>
        <td class="num">
          <div>${r.entryDate}</div>
          <div style="font-size:11px;color:var(--text-muted);">开盘 ${fmtRmb(r.entryPrice)}</div>
        </td>
        <td class="num">
          <div>${fmtRmb(r.currentPrice)}</div>
          <div style="font-size:11px;color:var(--text-muted);">T+${r.daysHeld}</div>
        </td>
        <td class="num ${pctClass(r.currentReturn)}" style="font-weight:700;">${fmtSignedPct(r.currentReturn)}</td>
        <td class="num ${pctClass(r.alpha)}" style="font-weight:600;">${fmtSignedPct(r.alpha)}</td>
        <td class="num hide-mobile">
          <span class="up">+${Number(r.mfe).toFixed(1)}%</span> / <span class="down">${Number(r.mae).toFixed(1)}%</span>
        </td>
        <td class="num hide-mobile">
          ${r.postStopRebound !== null && r.postStopRebound !== undefined ? `<span class="${pctClass(r.postStopRebound)}">${fmtSignedPct(r.postStopRebound, 1)}</span>` : "--"}
        </td>
        <td>
          ${statusTagHtml(r.status)}
          ${r.partialTakeProfit && r.status === "holding" ? '<span class="pill pill-red" style="font-size:10px;padding:0 5px;">已分批50%</span>' : ""}
          <div style="font-size:11px;color:var(--text-muted);margin-top:2px;">${r.exitReason || (r.exitDate ? r.exitDate : "持续跟踪中")}</div>
        </td>
      </tr>
    `
    )
    .join("");
}

export function renderCandidatesModalContent(data) {
  const list = data.candidates || [];
  if (!list.length) {
    return `<div class="empty-state">当日暂无 S 档趋势候选标的</div>`;
  }
  const rows = list
    .map(
      (c) => `
      <tr>
        <td class="num">${c.isTop5 ? `<span class="rank-num rank-${c.rank <= 3 ? c.rank : 3}">${c.rank}</span>` : c.rank}</td>
        <td>
          <strong class="kline-link btn-kline-open" data-ts-code="${c.tsCode}" data-stock-name="${c.stockName}">${c.stockName}</strong>
          <div class="stock-code">${c.tsCode} · ${c.industry}</div>
        </td>
        <td class="num"><strong>${c.score.toFixed(1)}</strong></td>
        <td><span class="pill ${c.entryType === "breakout" ? "pill-breakout" : "pill-pullback"}">${c.entryTypeLabel}</span></td>
        <td class="num">${fmtRmb(c.refBuyLow)} ~ ${fmtRmb(c.refBuyHigh)}</td>
        <td class="num down">${fmtRmb(c.stopLossPrice)} (-${c.stopLossPct.toFixed(1)}%)</td>
        <td>
          ${
            c.isTracked
              ? `<span class="pill pill-verified">已在持仓</span>`
              : `<button class="btn btn-outline btn-xs btn-track-add" data-signal-id="${c.signalId}">+ 持仓</button>`
          }
        </td>
      </tr>
    `
    )
    .join("");

  return `
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th>排名</th>
            <th>标的 (点击看K线)</th>
            <th class="num">趋势分</th>
            <th>买点类型</th>
            <th class="num">参考买点</th>
            <th class="num">硬止损位</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;
}

// ========== ECharts 渲染：带柔和渐变的赛马收益曲线 ==========
let equityChartInstance = null;

export function renderEquityChart(containerEl, equityCurve, activeName, shadowName) {
  if (!containerEl || typeof echarts === "undefined") return;
  if (!equityChartInstance) {
    equityChartInstance = echarts.init(containerEl);
    window.addEventListener("resize", () => equityChartInstance && equityChartInstance.resize());
  }
  const dates = equityCurve.dates || [];
  const series = [
    {
      name: activeName || "主策略",
      type: "line",
      smooth: 0.28,
      showSymbol: false,
      lineStyle: { width: 2.8, color: "#DF2935" },
      itemStyle: { color: "#DF2935" },
      areaStyle: {
        color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
          { offset: 0, color: "rgba(223, 41, 53, 0.14)" },
          { offset: 1, color: "rgba(223, 41, 53, 0.0)" },
        ]),
      },
      data: equityCurve.active || [],
    },
    {
      name: "沪深300基准",
      type: "line",
      smooth: 0.25,
      showSymbol: false,
      lineStyle: { width: 1.6, type: "dashed", color: "#94A3B8" },
      itemStyle: { color: "#94A3B8" },
      data: equityCurve.hs300 || [],
    },
  ];
  if (shadowName && equityCurve.shadow && equityCurve.shadow.length) {
    series.splice(1, 0, {
      name: shadowName,
      type: "line",
      smooth: 0.28,
      showSymbol: false,
      lineStyle: { width: 2.8, color: "#2563EB" },
      itemStyle: { color: "#2563EB" },
      areaStyle: {
        color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
          { offset: 0, color: "rgba(37, 99, 235, 0.12)" },
          { offset: 1, color: "rgba(37, 99, 235, 0.0)" },
        ]),
      },
      data: equityCurve.shadow,
    });
  }

  equityChartInstance.setOption(
    {
      tooltip: {
        trigger: "axis",
        backgroundColor: "rgba(15, 23, 42, 0.92)",
        borderWidth: 0,
        textStyle: { color: "#F8FAFC", fontSize: 12 },
        valueFormatter: (val) => `${Number(val) > 0 ? "+" : ""}${Number(val).toFixed(2)}%`,
      },
      legend: { top: 4, left: 8, textStyle: { fontSize: 12, color: "#475569" } },
      grid: { left: 50, right: 20, top: 40, bottom: 28 },
      xAxis: {
        type: "category",
        data: dates.map((d) => d.slice(5)),
        axisLine: { lineStyle: { color: "#E2E8F0" } },
        axisLabel: { color: "#64748B", fontSize: 11 },
      },
      yAxis: {
        type: "value",
        axisLabel: {
          color: "#64748B",
          fontSize: 11,
          formatter: (v) => `${v > 0 ? "+" : ""}${v}%`,
        },
        splitLine: { lineStyle: { color: "#F1F5F9" } },
      },
      series,
    },
    true
  );
  setTimeout(() => equityChartInstance && equityChartInstance.resize(), 60);
}

// ========== ECharts 渲染：增强版日K线 + MA10/20/60 + 成交额副图 + 错位参考标线 ==========
let klineChartInstance = null;

export function renderKlineChart(containerEl, data) {
  if (!containerEl || typeof echarts === "undefined") return;
  if (klineChartInstance) {
    klineChartInstance.dispose();
    klineChartInstance = null;
  }
  klineChartInstance = echarts.init(containerEl);

  const markLines = [];
  if (data.holding) {
    markLines.push({
      yAxis: data.holding.costPrice,
      name: "持仓成本",
      lineStyle: { color: "#7C3AED", type: "solid", width: 1.8 },
      label: { position: "insideStartTop", formatter: `成本 ¥${data.holding.costPrice}`, color: "#7C3AED", fontWeight: 600 },
    });
    markLines.push({
      yAxis: data.holding.stopLossPrice,
      name: "硬止损位",
      lineStyle: { color: "#00897B", type: "dashed", width: 1.8 },
      label: { position: "insideEndBottom", formatter: `硬止损 ¥${data.holding.stopLossPrice}`, color: "#00897B", fontWeight: 600 },
    });
  } else if (data.signal) {
    markLines.push({
      yAxis: data.signal.stopLossPrice,
      name: "硬止损位",
      lineStyle: { color: "#00897B", type: "dashed", width: 1.8 },
      label: { position: "insideEndBottom", formatter: `硬止损 ¥${data.signal.stopLossPrice}`, color: "#00897B", fontWeight: 600 },
    });
    markLines.push({
      yAxis: data.signal.refBuyHigh,
      name: "买点上沿",
      lineStyle: { color: "#DF2935", type: "dotted", width: 1.5 },
      label: { position: "insideStartTop", formatter: `买点上沿 ¥${data.signal.refBuyHigh}`, color: "#DF2935", fontWeight: 600 },
    });
  }
  if (data.signal && data.signal.refBoxHigh) {
    markLines.push({
      yAxis: data.signal.refBoxHigh,
      name: "30日箱体上沿",
      lineStyle: { color: "#D97706", type: "dashed", width: 1.2 },
      label: { position: "insideEndTop", formatter: `箱体上沿 ¥${data.signal.refBoxHigh}`, color: "#D97706", fontWeight: 600 },
    });
  }

  const dates = (data.dates || []).map((d) => d.slice(5));
  const ohlc = data.ohlc || [];
  const volBars = (data.volumes || []).map((v, idx) => {
    const bar = ohlc[idx];
    const isUp = bar ? bar[1] >= bar[0] : true;
    return {
      value: v,
      itemStyle: { color: isUp ? "rgba(223, 41, 53, 0.72)" : "rgba(0, 137, 123, 0.72)", borderRadius: [2, 2, 0, 0] },
    };
  });

  klineChartInstance.setOption({
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "cross" },
      backgroundColor: "rgba(15, 23, 42, 0.92)",
      borderWidth: 0,
      textStyle: { color: "#F8FAFC", fontSize: 12 },
    },
    axisPointer: { link: [{ xAxisIndex: "all" }] },
    legend: { top: 2, left: 6, textStyle: { fontSize: 11, color: "#475569" } },
    grid: [
      { left: 54, right: 24, top: 34, height: "57%" },
      { left: 54, right: 24, top: "73%", height: "19%" },
    ],
    xAxis: [
      {
        type: "category",
        data: dates,
        axisLine: { lineStyle: { color: "#E2E8F0" } },
        axisLabel: { show: false },
      },
      {
        type: "category",
        gridIndex: 1,
        data: dates,
        axisLine: { lineStyle: { color: "#E2E8F0" } },
        axisLabel: { fontSize: 11, color: "#64748B" },
      },
    ],
    yAxis: [
      {
        type: "value",
        scale: true,
        splitLine: { lineStyle: { color: "#F1F5F9" } },
        axisLabel: { fontSize: 11, color: "#64748B" },
      },
      {
        type: "value",
        gridIndex: 1,
        splitNumber: 2,
        splitLine: { show: false },
        axisLabel: { fontSize: 10, color: "#64748B", formatter: (v) => `${v}亿` },
      },
    ],
    series: [
      {
        name: "日K(qfq)",
        type: "candlestick",
        data: ohlc,
        itemStyle: {
          color: "#DF2935",
          color0: "#00897B",
          borderColor: "#DF2935",
          borderColor0: "#00897B",
        },
        markLine: markLines.length ? { symbol: "none", data: markLines } : undefined,
      },
      {
        name: "MA10",
        type: "line",
        data: data.ma10 || [],
        smooth: true,
        showSymbol: false,
        lineStyle: { width: 1.3, color: "#8B5CF6" },
      },
      {
        name: "MA20",
        type: "line",
        data: data.ma20 || [],
        smooth: true,
        showSymbol: false,
        lineStyle: { width: 1.9, color: "#2563EB" },
      },
      {
        name: "MA60",
        type: "line",
        data: data.ma60 || [],
        smooth: true,
        showSymbol: false,
        lineStyle: { width: 1.5, color: "#F59E0B" },
      },
      {
        name: "成交额(亿)",
        type: "bar",
        xAxisIndex: 1,
        yAxisIndex: 1,
        data: volBars,
      },
      {
        name: "20日均额",
        type: "line",
        xAxisIndex: 1,
        yAxisIndex: 1,
        data: data.volMa20 || [],
        smooth: true,
        showSymbol: false,
        lineStyle: { width: 1.4, color: "#475569" },
      },
    ],
  });
}
