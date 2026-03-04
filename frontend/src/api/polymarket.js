/**
 * API client for the Polymarket Arbitrage backend.
 */

const API_BASE = '/api';

async function fetchJSON(url, options = {}) {
  const res = await fetch(`${API_BASE}${url}`, {
    headers: { 'Content-Type': 'application/json', ...options.headers },
    ...options,
  });
  if (!res.ok) {
    throw new Error(`API error: ${res.status} ${res.statusText}`);
  }
  return res.json();
}

// Health & Config
export const getHealth = () => fetchJSON('/health');
export const getConfig = () => fetchJSON('/config');

// Markets
export const getMarkets = (params = {}) => {
  const qs = new URLSearchParams(params).toString();
  return fetchJSON(`/markets/${qs ? '?' + qs : ''}`);
};
export const getMarket = (id) => fetchJSON(`/markets/${id}`);
export const getMarketStats = () => fetchJSON('/markets/stats/overview');
export const getCategories = () => fetchJSON('/markets/categories/list');

// Arbitrage
export const getOpportunities = (params = {}) => {
  const qs = new URLSearchParams(params).toString();
  return fetchJSON(`/arbitrage/opportunities${qs ? '?' + qs : ''}`);
};
export const getOpportunity = (id) => fetchJSON(`/arbitrage/opportunities/${id}`);
export const getStrategies = () => fetchJSON('/arbitrage/strategies');
export const getOpportunityHistory = (params = {}) => {
  const qs = new URLSearchParams(params).toString();
  return fetchJSON(`/arbitrage/history${qs ? '?' + qs : ''}`);
};

// Execution
export const executeOpportunity = (data) =>
  fetchJSON('/execution/execute', {
    method: 'POST',
    body: JSON.stringify(data),
  });
export const toggleKillSwitch = (active) =>
  fetchJSON('/execution/kill-switch', {
    method: 'POST',
    body: JSON.stringify({ active }),
  });
export const getExecutionMode = () => fetchJSON('/execution/mode');
export const getExecutionLog = (limit = 50) =>
  fetchJSON(`/execution/log?limit=${limit}`);

// Positions
export const getPositions = (params = {}) => {
  const qs = new URLSearchParams(params).toString();
  return fetchJSON(`/positions/${qs ? '?' + qs : ''}`);
};
export const getPosition = (id) => fetchJSON(`/positions/${id}`);
export const getPnlSummary = () => fetchJSON('/positions/pnl');
export const getCapitalUtilization = () => fetchJSON('/positions/capital');

// Analysis
export const analyzeOpportunity = (id) =>
  fetchJSON(`/arbitrage/opportunities/${id}/analyze`, { method: 'POST' });
export const getAnalysis = (id) =>
  fetchJSON(`/arbitrage/opportunities/${id}/analysis`);

// Auto Mode
export const getAutoMode = () => fetchJSON('/execution/auto-mode');
export const setAutoMode = (enabled) =>
  fetchJSON('/execution/auto-mode', {
    method: 'POST',
    body: JSON.stringify({ enabled }),
  });

// Performance
export const getPerformance = () => fetchJSON('/performance');

// Risk Parameters
export const getRiskParams = () => fetchJSON('/execution/risk-params');
export const updateRiskParams = (params) =>
  fetchJSON('/execution/risk-params', {
    method: 'POST',
    body: JSON.stringify(params),
  });

// WebSocket for real-time alerts
export function connectAlerts(onMessage, options = {}) {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = new WebSocket(`${protocol}//${window.location.host}/ws/alerts`);

  ws.onopen = () => {
    if (options.minRoi || options.strategies) {
      ws.send(JSON.stringify({
        min_roi: options.minRoi || 0,
        strategies: options.strategies || [],
      }));
    }
  };

  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);
      onMessage(data);
    } catch {
      console.error('Failed to parse WebSocket message');
    }
  };

  ws.onerror = (err) => console.error('WebSocket error:', err);

  return ws;
}
