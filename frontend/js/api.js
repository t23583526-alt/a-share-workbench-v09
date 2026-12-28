// FastAPI 接口请求封装（含离线兜底 Mock）

const API_BASE = "";

let offlineMode = false;

export function isOfflineMode() {
  return offlineMode;
}

async function requestJson(url, options = {}) {
  try {
    const res = await fetch(`${API_BASE}${url}`, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const j = await res.json();
        detail = j.detail || detail;
      } catch {
        detail = (await res.text()) || detail;
      }
      throw new Error(detail);
    }
    offlineMode = false;
    return await res.json();
  } catch (err) {
    if (err instanceof TypeError) {
      offlineMode = true;
    }
    throw err;
  }
}

const FALLBACK_DASHBOARD = {
  meta: {
    tradeDate: "2026-12-28",
    signalDate: "2026-12-28",
    isFallbackSignalDate: false,
    dataSourceMode: "mock",
    universeCount: 54,
    isRealtimeConnected: false,
    quoteTime: "离线兜底",
    marketSession: { isTrading: false, sessionLabel: "离线模式" },
    indices: {},
    marketLight: "yellow",
    marketLabel: "震荡市",
    maxPositionPct: 30,
    hs300AboveMa20: true,
    csi1000AboveMa20: false,
    regimeDetail: { hs300BiasMa20: 0, csi1000BiasMa20: 0, totalMarketAmountYi: 0, avgMarketAmount20dYi: 0, amountRatio20d: 1, history20d: [] },
    activeVersionId: "trend_v0.9_main",
    activeVerifyStatus: "pending",
    dataSources: [],
  },
  focusStocks: [],
  allSCandidatesCount: 0,
  alerts: { totalCount: 0, takeProfit: [], stopLoss: [] },
  personalPositions: [],
  activeHoldings: [],
};

export async function fetchDashboard(forceRt = false) {
  try {
    const q = forceRt ? "?force_rt=true" : "";
    return await requestJson(`/api/v09/dashboard${q}`);
  } catch (err) {
    if (offlineMode) return structuredClone(FALLBACK_DASHBOARD);
    throw err;
  }
}

export async function fetchRealtimeQuotes(force = true) {
  return await requestJson(`/api/v09/realtime/quotes?force=${force ? "true" : "false"}`);
}

export async function postSyncRealData(refreshMeta = false) {
  return await requestJson(`/api/v09/sync/real?refresh_meta=${refreshMeta ? "true" : "false"}`, {
    method: "POST",
  });
}

export async function fetchCandidates() {
  return await requestJson("/api/v09/candidates");
}

export async function fetchStrategyLab() {
  return await requestJson("/api/v09/strategy-lab");
}

export async function postAddTracking(signalId, extra = {}) {
  return await requestJson("/api/v09/tracking/add", {
    method: "POST",
    body: JSON.stringify({ signal_id: signalId, ...extra }),
  });
}

export async function postCreatePosition(payload) {
  return await requestJson("/api/v09/positions/add", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function patchUpdatePosition(positionId, payload) {
  return await requestJson(`/api/v09/positions/${positionId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function postClosePosition(positionId, payload = {}) {
  return await requestJson(`/api/v09/positions/${positionId}/close`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function deletePosition(positionId) {
  return await requestJson(`/api/v09/positions/${positionId}`, {
    method: "DELETE",
  });
}

export async function postAddWatchlist(payload) {
  return await requestJson("/api/v09/watchlist/add", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function postCreateShadowStrategy(payload) {
  return await requestJson("/api/v09/strategy/shadow/create", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function postPromoteStrategy(shadowVersionId) {
  return await requestJson("/api/v09/strategy/promote", {
    method: "POST",
    body: JSON.stringify({ shadow_version_id: shadowVersionId }),
  });
}

export async function fetchStockKline(tsCode, limit = 60) {
  return await requestJson(`/api/v09/stock/${encodeURIComponent(tsCode)}/kline?limit=${limit}`);
}

export function getLedgerExportUrl(status = "all") {
  return `/api/v09/ledger/export.csv?status=${encodeURIComponent(status)}`;
}
