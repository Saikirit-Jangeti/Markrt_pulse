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
  predict:      (symbol)  => api.get(`/ml/predict/${symbol}`),
  predictBatch: (symbols) => api.post('/ml/predict/batch', { symbols }),
  status:       ()        => api.get('/ml/status'),
};

export default api;