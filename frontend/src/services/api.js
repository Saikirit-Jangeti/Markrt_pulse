import axios from 'axios';

const API_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000';

const api = axios.create({
  baseURL: API_URL,
  timeout: 60000,  // 60s for ML predictions (they take longer)
});

api.interceptors.request.use((config) => {
  const token = localStorage.getItem('marketpulse_token');
  if (token) config.headers.Authorization = `Bearer ${token}`;
  return config;
});

api.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error.response?.status === 401) {
      localStorage.removeItem('marketpulse_token');
      localStorage.removeItem('marketpulse_user');
      window.location.href = '/login';
    }
    return Promise.reject(error);
  }
);

export const authAPI = {
  register: (data) => api.post('/register', data),
  login:    (data) => api.post('/login', data),
  getMe:    ()     => api.get('/me'),
};

export const stockAPI = {
  getAll:        (params)         => api.get('/stocks', { params }),
  getOverview:   ()               => api.get('/stocks/overview'),
  getStock:      (symbol)         => api.get(`/stock/${symbol}`),
  getSignal:     (symbol)         => api.get(`/signal/${symbol}`),
  getHistory:    (symbol, period) => api.get(`/history/${symbol}`, { params: { period } }),
  search:        (q)              => api.get('/search/stocks', { params: { q } }),
  refresh:       (symbol)         => api.post(`/refresh/${symbol}`),
  getLivePrices: (symbols)        => api.post('/stocks/live', { symbols }),
  analyzeChart:  (formData)       => api.post('/analyze-chart', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 90000,
  }),
};

export const portfolioAPI = {
  get:    ()             => api.get('/portfolio'),
  add:    (data)         => api.post('/portfolio/add', data),
  remove: (symbol)       => api.delete(`/portfolio/${symbol}`),
  update: (symbol, data) => api.put(`/portfolio/${symbol}`, data),
};

export const adminAPI = {
  getUsers:     ()      => api.get('/admin/users'),
  deleteUser:   (id)    => api.delete(`/admin/users/${id}`),
  updateStocks: ()      => api.post('/admin/update-stocks'),
  getSignals:   ()      => api.get('/admin/stocks/signals'),
  getLogs:      (limit) => api.get('/admin/logs', { params: { limit } }),
  getStats:     ()      => api.get('/admin/stats'),
};

export const intradayAPI = {
  getSignal:  (symbol, interval = '5m') => api.get(`/intraday/${symbol}`, { params: { interval } }),
  getOptions: (symbol)                   => api.get(`/intraday/${symbol}/options`),
  getBatch:   (symbols, interval = '5m') => api.post('/intraday/batch', { symbols, interval }),
};

// ── ML Prediction API ← NEW ──────────────────────────────────
export const mlAPI = {
  predict:      (symbol)                 => api.get(`/ml/predict/${symbol}`),
  predictBatch: (symbols)                => api.post('/ml/predict/batch', { symbols }),
  decision:     (symbol, tf = '15m')     => api.get(`/ml/decision/${symbol}`, { params: { timeframe: tf } }),
  status:       ()                       => api.get('/ml/status'),
};

export const brokerAPI = {
  status:           ()     => api.get('/broker/status'),
  connect:          (data) => api.post('/broker/groww/connect', data),
  disconnect:       ()     => api.post('/broker/groww/disconnect'),
  sync:             ()     => api.get('/broker/groww/sync'),
  reconcile:        ()     => api.post('/broker/reconcile'),
  compliance:       ()     => api.get('/broker/compliance'),
  updateCompliance: (data) => api.post('/broker/compliance', data),
  orders:           ()     => api.get('/broker/orders'),
  cancelOrder:      (orderId) => api.post(`/broker/orders/${orderId}/cancel`),
  modifyOrder:      (orderId, data) => api.post(`/broker/orders/${orderId}/modify`, data),
  sellPosition:     (data) => api.post('/broker/positions/sell', data),
  quote:            (sym)  => api.get(`/broker/quote/${sym}`),
};

export const healthAPI = {
  get: () => api.get('/health'),
};

export const walletAPI = {
  get: () => api.get('/wallet'),
};

export const marketDataAPI = {
  status:  ()                    => api.get('/market-data/status'),
  indices: ()                    => api.get('/market-data/indices'),
  candles: (symbol, tf = '5m')   => api.get(`/market-data/candles/${symbol}`, { params: { timeframe: tf } }),
};

export const scannerAPI = {
  opportunities: (params) => api.get('/scanner/opportunities', { params }),
};

export const patternsAPI = {
  get: (symbol, tf = '5m') => api.get(`/patterns/${symbol}`, { params: { timeframe: tf } }),
};

export const regimeAPI = {
  get: (symbol, tf = '15m') => api.get(`/market-regime/${symbol}`, { params: { timeframe: tf } }),
};

export const strategiesAPI = {
  list:        ()                  => api.get('/strategies'),
  evaluate:    (symbol, tf = '5m') => api.get(`/strategies/evaluate/${symbol}`, { params: { timeframe: tf } }),
  performance: ()                  => api.get('/strategies/performance'),
};

export const riskAPI = {
  status:          ()                  => api.get('/risk/status'),
  getConfig:       ()                  => api.get('/risk/config'),
  updateConfig:    (data)              => api.put('/risk/config', data),
  pause:           ()                  => api.post('/risk/pause'),
  resume:          ()                  => api.post('/risk/resume'),
  killSwitch:      ()                  => api.post('/risk/kill-switch'),
  resetKillSwitch: (authorize = true)  => api.post('/risk/reset-kill-switch', { authorize_restart: authorize }),
  events:          ()                  => api.get('/risk/events'),
};

export const backtestAPI = {
  run:     (data)   => api.post('/backtest/run', data, { timeout: 120000 }),
  results: (symbol) => api.get('/backtest/results', { params: symbol ? { symbol } : {} }),
};

export const paperAPI = {
  status:      ()        => api.get('/paper/status'),
  updateCfg:   (data)    => api.put('/paper/config', data),
  start:       ()        => api.post('/auto-trader/paper/start'),
  stop:        ()        => api.post('/auto-trader/paper/stop'),
  runCycle:    ()        => api.post('/paper/run-cycle'),
  order:       (data)    => api.post('/paper/order', data),
  close:       (tradeId) => api.post(`/paper/close/${tradeId}`),
  positions:   ()        => api.get('/paper/positions'),
  history:     ()        => api.get('/paper/history'),
  performance: ()        => api.get('/paper/performance'),
};

export const alertsAPI = {
  list:     (limit = 50) => api.get('/alerts/notifications', { params: { limit } }),
  markRead: (id)         => api.post(`/alerts/read/${id}`),
  config:   (data)       => api.put('/alerts/config', data),
};

export const autoTraderAPI = {
  status:           ()        => api.get('/auto-trader/status'),
  getConfig:        ()        => api.get('/auto-trader/config'),
  updateConfig:     (data)    => api.put('/auto-trader/config', data),
  toggle:           (enabled) => api.post('/auto-trader/toggle', { enabled }),
  setMode:          (operating_mode, confirm_live_trading = false) =>
    api.post('/auto-trader/mode', { operating_mode, confirm_live_trading }),
  liveEnable:       (confirm) => api.post('/auto-trader/live/enable', { confirm_live_trading: confirm }),
  liveDisable:      ()        => api.post('/auto-trader/live/disable'),
  pause:            ()        => api.post('/auto-trader/pause'),
  resume:           ()        => api.post('/auto-trader/resume'),
  emergency:        ()        => api.post('/auto-trader/emergency'),
  killSwitch:       ()        => api.post('/auto-trader/kill-switch'),
  getOpportunities: ()        => api.get('/auto-trader/opportunities'),
  runCycle:         ()        => api.post('/auto-trader/run-cycle'),
  getTrades:        ()        => api.get('/auto-trader/trades'),
  positions:        ()        => api.get('/auto-trader/positions'),
  orders:           ()        => api.get('/auto-trader/orders'),
  tradeHistory:     ()        => api.get('/auto-trader/trade-history'),
  stopLossHistory:  ()        => api.get('/auto-trader/stop-loss-history'),
  getLogs:          ()        => api.get('/auto-trader/logs'),
  manualOrder:      (data)    => api.post('/auto-trader/manual-order', data),
  closeTrade:       (tradeId) => api.post(`/auto-trader/close/${tradeId}`),
};

export default api;