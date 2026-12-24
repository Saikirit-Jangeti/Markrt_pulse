import React, { useState, useEffect, useCallback } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  Bot,
  TrendingUp,
  TrendingDown,
  Activity,
  Shield,
  ShieldAlert,
  AlertTriangle,
  CheckCircle2,
  RefreshCw,
  Play,
  Pause,
  Square,
  Power,
  Sliders,
  Zap,
  Layers,
  FileText,
  BarChart3,
  Bell,
  Lock,
  Unlock,
  X,
  Clock,
  Target,
} from 'lucide-react';
import {
  walletAPI,
  brokerAPI,
  marketDataAPI,
  scannerAPI,
  regimeAPI,
  strategiesAPI,
  riskAPI,
  backtestAPI,
  paperAPI,
  alertsAPI,
  autoTraderAPI,
} from '../services/api';

const fmtINR = (v) =>
  new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    maximumFractionDigits: 2,
  }).format(Number(v || 0));

const fmtNum = (v, d = 2) => {
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(d) : '--';
};

const STATE_BADGE = {
  FILLED: 'bg-buy-dim text-buy border-buy/30',
  EXITED: 'bg-surface-hover text-gray-300 border-border',
  OPEN: 'bg-primary-dim text-primary border-primary/30',
  SUBMITTED: 'bg-primary-dim text-primary border-primary/30',
  PARTIALLY_FILLED: 'bg-hold-dim text-hold border-hold/30',
  PENDING: 'bg-hold-dim text-hold border-hold/30',
  CANCEL_PENDING: 'bg-hold-dim text-hold border-hold/30',
  EXIT_PENDING: 'bg-hold-dim text-hold border-hold/30',
  CANCELLED: 'bg-surface-hover text-gray-400 border-border',
  REJECTED: 'bg-sell-dim text-sell border-sell/30',
  ERROR: 'bg-sell-dim text-sell border-sell/30',
};

const ACTION_BADGE = {
  'STRONG BUY CANDIDATE': 'bg-buy-dim text-buy border-buy/40',
  'BUY CANDIDATE': 'bg-buy-dim text-buy border-buy/30',
  BUY: 'bg-buy-dim text-buy border-buy/30',
  'SELL CANDIDATE': 'bg-sell-dim text-sell border-sell/30',
  SELL: 'bg-sell-dim text-sell border-sell/30',
  HOLD: 'bg-hold-dim text-hold border-hold/30',
  'NO TRADE': 'bg-surface-hover text-gray-400 border-border',
};

export default function AutoTrader() {
  const [activeTab, setActiveTab] = useState('scanner');
  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState('');
  const [banner, setBanner] = useState(null);

  // Market & Regime Overview (A)
  const [indices, setIndices] = useState([]);
  const [marketOpen, setMarketOpen] = useState(false);
  const [mdStatus, setMdStatus] = useState(null);
  const [regimeSymbol, setRegimeSymbol] = useState('NIFTY');
  const [regimeData, setRegimeData] = useState(null);

  // Broker & Wallet
  const [walletData, setWalletData] = useState(null);
  const [autoStatus, setAutoStatus] = useState(null);

  // Risk (E)
  const [riskStatus, setRiskStatus] = useState(null);
  const [riskEvents, setRiskEvents] = useState([]);
  const [riskForm, setRiskForm] = useState({});

  // AI Scanner (B)
  const [scannerData, setScannerData] = useState({ opportunities: [], no_trade_symbols: [] });
  const [scannerTf, setScannerTf] = useState('15m');

  // Positions & Trade Manager (C, D)
  const [livePositions, setLivePositions] = useState([]);
  const [slHistory, setSlHistory] = useState([]);
  const [paperStatus, setPaperStatus] = useState(null);
  const [paperPositions, setPaperPositions] = useState([]);
  const [paperHistory, setPaperHistory] = useState([]);

  // Execution Monitor (F)
  const [brokerOrders, setBrokerOrders] = useState([]);
  const [tradeHistory, setTradeHistory] = useState([]);
  const [autoLogs, setAutoLogs] = useState([]);

  // Strategies & Backtest
  const [strategies, setStrategies] = useState([]);
  const [strategyPerf, setStrategyPerf] = useState(null);
  const [btParams, setBtParams] = useState({
    symbol: 'RELIANCE',
    timeframe: '15m',
    strategy_id: 'TREND_FOLLOWING',
    lookback_days: 60,
    initial_capital: 100000,
    risk_per_trade_pct: 1.0,
    slippage_bps: 5,
    spread_bps: 3,
    product: 'MIS',
    walk_forward_folds: 3,
  });
  const [btResult, setBtResult] = useState(null);
  const [btHistory, setBtHistory] = useState([]);

  // Alerts
  const [alerts, setAlerts] = useState([]);
  const [unreadAlerts, setUnreadAlerts] = useState(0);

  // Explicit Live Trading Confirmation Modal (G)
  const [showLiveModal, setShowLiveModal] = useState(false);
  const [liveConfirmAck, setLiveConfirmAck] = useState(false);

  // Direct Live Groww Order Ticket
  const [manualOrder, setManualOrder] = useState({
    symbol: 'RELIANCE',
    side: 'BUY',
    quantity: 1,
    product: 'MIS',
    order_type: 'MARKET',
    limit_price: '',
    stop_loss: '',
    target: '',
  });

  const notify = (type, message) => {
    setBanner({ type, message });
    setTimeout(() => setBanner((b) => (b?.message === message ? null : b)), 6000);
  };

  const fetchAll = useCallback(async (quiet = false, targetTab = activeTab) => {
    if (!quiet) setLoading(true);
    try {
      // 1. Core status & market strip (always needed)
      const corePromise = Promise.allSettled([
        marketDataAPI.indices(),
        marketDataAPI.status(),
        regimeAPI.get(regimeSymbol, '15m'),
        walletAPI.get(),
        autoTraderAPI.status(),
        riskAPI.status(),
        paperAPI.status(),
      ]);

      // 2. Tab-specific data (only fetch what the user is currently viewing)
      let tabRequests = [];
      if (targetTab === 'scanner') {
        tabRequests = [scannerAPI.opportunities({ timeframe: scannerTf })];
      } else if (targetTab === 'positions') {
        tabRequests = [
          autoTraderAPI.positions(),
          autoTraderAPI.stopLossHistory(),
          paperAPI.positions(),
        ];
      } else if (targetTab === 'execution') {
        tabRequests = [
          autoTraderAPI.orders(),
          autoTraderAPI.tradeHistory(),
          paperAPI.history(),
          autoTraderAPI.getLogs(),
        ];
      } else if (targetTab === 'strategies') {
        tabRequests = [
          strategiesAPI.list(),
          strategiesAPI.performance(),
          backtestAPI.results(),
        ];
      } else if (targetTab === 'risk') {
        tabRequests = [
          riskAPI.events(),
          alertsAPI.list(30),
        ];
      }

      const [coreRes, tabRes] = await Promise.all([
        corePromise,
        Promise.allSettled(tabRequests),
      ]);

      const cVal = (i, fallback = null) =>
        coreRes[i]?.status === 'fulfilled' ? coreRes[i].value.data : fallback;
      const tVal = (i, fallback = null) =>
        tabRes[i]?.status === 'fulfilled' ? tabRes[i].value.data : fallback;

      const idxRes = cVal(0);
      if (idxRes) {
        setIndices(idxRes.indices || []);
        setMarketOpen(Boolean(idxRes.market_open));
      }
      setMdStatus(cVal(1));
      setRegimeData(cVal(2));
      setWalletData(cVal(3));
      setAutoStatus(cVal(4));

      const rk = cVal(5);
      if (rk) {
        setRiskStatus(rk);
        setRiskForm((prev) => (Object.keys(prev).length ? prev : rk.config || {}));
      }
      setPaperStatus(cVal(6));

      if (targetTab === 'scanner') {
        const sc = tVal(0);
        if (sc) setScannerData(sc);
      } else if (targetTab === 'positions') {
        setLivePositions(tVal(0)?.positions || []);
        setSlHistory(tVal(1)?.history || []);
        setPaperPositions(tVal(2)?.positions || []);
      } else if (targetTab === 'execution') {
        setBrokerOrders(tVal(0)?.orders || []);
        setTradeHistory(tVal(1)?.trades || []);
        setPaperHistory(tVal(2)?.history || []);
        setAutoLogs(tVal(3)?.logs || []);
      } else if (targetTab === 'strategies') {
        setStrategies(tVal(0)?.strategies || []);
        setStrategyPerf(tVal(1));
        setBtHistory(tVal(2)?.results || []);
      } else if (targetTab === 'risk') {
        setRiskEvents(tVal(0)?.events || []);
        const al = tVal(1);
        if (al) {
          setAlerts(al.alerts || []);
          setUnreadAlerts(al.unread_count || 0);
        }
      }
    } catch (err) {
      notify('error', err?.response?.data?.detail || 'Failed to load control centre data');
    } finally {
      setLoading(false);
    }
  }, [regimeSymbol, scannerTf, activeTab]);

  useEffect(() => {
    fetchAll(false, activeTab);
    const id = setInterval(() => {
      if (typeof document === 'undefined' || !document.hidden) {
        fetchAll(true, activeTab);
      }
    }, 30000);
    return () => clearInterval(id);
  }, [fetchAll, activeTab]);

  const runAction = async (label, fn, successMsg) => {
    setBusyAction(label);
    try {
      const res = await fn();
      notify('success', successMsg || res?.data?.message || `${label} completed`);
      await fetchAll(true);
      return res?.data;
    } catch (err) {
      notify('error', err?.response?.data?.detail || `${label} failed`);
      return null;
    } finally {
      setBusyAction('');
    }
  };

  const handleEnableLive = async () => {
    if (!liveConfirmAck) return;
    const data = await runAction(
      'live-enable',
      () => autoTraderAPI.liveEnable(true),
      'Live Autonomous Trading ENABLED with confirmed risk limits'
    );
    if (data) {
      setShowLiveModal(false);
      setLiveConfirmAck(false);
    }
  };

  const handleRunBacktest = async (e) => {
    e.preventDefault();
    const res = await runAction(
      'backtest',
      () => backtestAPI.run(btParams),
      `Backtest completed for ${btParams.symbol} (${btParams.strategy_id})`
    );
    if (res) setBtResult(res);
  };

  const handleSaveRiskConfig = async (e) => {
    e.preventDefault();
    await runAction('risk-save', () => riskAPI.updateConfig(riskForm), 'Risk limits updated');
  };

  const handleSubmitDirectOrder = async (e) => {
    e.preventDefault();
    const sym = (manualOrder.symbol || '').trim().toUpperCase();
    if (!sym || !manualOrder.quantity) return;
    if (!window.confirm(`Submit REAL Groww ${manualOrder.side} ${manualOrder.order_type} order for ${manualOrder.quantity} ${sym} (${manualOrder.product})?`)) return;
    await runAction(
      'direct-order',
      () =>
        autoTraderAPI.manualOrder({
          symbol: sym,
          side: manualOrder.side,
          quantity: Number(manualOrder.quantity),
          product: manualOrder.product,
          order_type: manualOrder.order_type,
          limit_price: manualOrder.order_type === 'LIMIT' && manualOrder.limit_price ? Number(manualOrder.limit_price) : undefined,
          stop_loss: manualOrder.stop_loss ? Number(manualOrder.stop_loss) : undefined,
          target: manualOrder.target ? Number(manualOrder.target) : undefined,
        }),
      `Real Groww ${manualOrder.side} order submitted for ${sym}`
    );
  };

  const paperEnabled = Boolean(paperStatus?.config?.enabled);
  const liveEnabled = Boolean(autoStatus?.enabled || autoStatus?.live_enabled);
  const operatingMode = liveEnabled
    ? 'live'
    : paperEnabled
    ? 'paper'
    : autoStatus?.operating_mode || 'analysis';
  const entriesPaused = Boolean(riskStatus?.config?.pause_new_entries);
  const killSwitchActive = Boolean(riskStatus?.config?.kill_switch_active);
  const brokerConnected = Boolean(walletData?.connected && !walletData?.token_expired);
  const reconciliationBlocked = Boolean(walletData?.reconciliation_blocked || autoStatus?.reconciliation_blocked);
  const clearCash = Number(walletData?.wallet?.clear_cash ?? riskStatus?.metrics?.available_cash ?? 0);
  const riskMetrics = riskStatus?.metrics || {};
  const riskCfg = riskStatus?.config || {};

  const indexCards = indices.slice(0, 8);

  const TABS = [
    { id: 'scanner', label: 'AI Scanner', icon: Zap, badge: scannerData.actionable_count || 0 },
    {
      id: 'positions',
      label: 'Positions & SL Manager',
      icon: Layers,
      badge: livePositions.length + paperPositions.length,
    },
    { id: 'execution', label: 'Execution Monitor', icon: Activity, badge: brokerOrders.length },
    { id: 'strategies', label: 'Strategies & Backtest', icon: BarChart3 },
    { id: 'risk', label: 'Risk, Alerts & Audit', icon: Shield, badge: unreadAlerts },
  ];

  return (
    <div className="space-y-5">
      {/* Header & Trading Mode Controls (G) */}
      <div className="bg-surface border border-border rounded-xl p-5 flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
        <div className="flex items-start gap-3">
          <div className="p-2.5 rounded-xl bg-primary-dim border border-primary/30 text-primary">
            <Bot className="w-6 h-6" />
          </div>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-xl font-bold text-white">AutoTrader Control Centre</h1>
              <span className="px-2 py-0.5 text-[11px] font-bold rounded-full bg-bg text-primary border border-primary/30 uppercase">
                Mode: {operatingMode}
              </span>
              <span
                className={`px-2 py-0.5 text-[11px] font-semibold rounded-full border ${
                  marketOpen
                    ? 'bg-buy-dim text-buy border-buy/30'
                    : 'bg-surface-hover text-gray-400 border-border'
                }`}
              >
                {marketOpen ? 'NSE OPEN' : 'NSE CLOSED'}
              </span>
              {liveEnabled && (
                <span className="px-2 py-0.5 text-[11px] font-bold rounded-full bg-buy-dim text-buy border border-buy/40 animate-pulse">
                  LIVE AUTO ACTIVE
                </span>
              )}
              {paperEnabled && (
                <span className="px-2 py-0.5 text-[11px] font-bold rounded-full bg-primary-dim text-primary border border-primary/40">
                  PAPER ACTIVE
                </span>
              )}
              {entriesPaused && (
                <span className="px-2 py-0.5 text-[11px] font-bold rounded-full bg-hold-dim text-hold border border-hold/40">
                  ENTRIES PAUSED
                </span>
              )}
              {killSwitchActive && (
                <span className="px-2 py-0.5 text-[11px] font-bold rounded-full bg-sell-dim text-sell border border-sell/50">
                  KILL SWITCH LOCKED
                </span>
              )}
              {reconciliationBlocked && (
                <span className="px-2 py-0.5 text-[11px] font-bold rounded-full bg-sell-dim text-sell border border-sell/50">
                  RECONCILIATION BLOCKED
                </span>
              )}
            </div>
            <p className="text-xs text-gray-400 mt-1">
              Real-money Groww execution is strictly guarded by risk controls, broker reconciliation, and isolated paper simulation.
            </p>
          </div>
        </div>

        {/* Control Buttons (G) */}
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center bg-bg border border-border rounded-lg p-0.5 text-[11px] font-semibold">
            {['analysis', 'paper', 'live'].map((m) => (
              <button
                key={m}
                disabled={!!busyAction}
                onClick={() => {
                  if (m === 'live') {
                    setLiveConfirmAck(false);
                    setShowLiveModal(true);
                  } else {
                    runAction(`mode-${m}`, () => autoTraderAPI.setMode(m, false), `Switched to ${m.toUpperCase()} mode`);
                  }
                }}
                className={`px-2.5 py-1 rounded uppercase transition ${
                  operatingMode === m
                    ? m === 'live'
                      ? 'bg-buy text-black font-bold'
                      : m === 'paper'
                      ? 'bg-primary text-black font-bold'
                      : 'bg-surface-hover text-white'
                    : 'text-gray-400 hover:text-white'
                }`}
              >
                {m}
              </button>
            ))}
          </div>
          <button
            onClick={() => fetchAll(false)}
            disabled={loading || !!busyAction}
            className="px-3 py-2 rounded-lg bg-surface-hover hover:bg-border text-xs font-medium text-gray-200 flex items-center gap-1.5 border border-border"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>

          {!paperEnabled ? (
            <button
              onClick={() => runAction('paper-start', () => paperAPI.start(), 'Paper Trading started')}
              disabled={!!busyAction}
              className="px-3 py-2 rounded-lg bg-primary-dim hover:bg-primary/25 text-primary border border-primary/40 text-xs font-semibold flex items-center gap-1.5"
            >
              <Play className="w-3.5 h-3.5" />
              Start Paper
            </button>
          ) : (
            <button
              onClick={() => runAction('paper-stop', () => paperAPI.stop(), 'Paper Trading stopped')}
              disabled={!!busyAction}
              className="px-3 py-2 rounded-lg bg-surface-hover hover:bg-border text-gray-200 border border-border text-xs font-semibold flex items-center gap-1.5"
            >
              <Square className="w-3.5 h-3.5 text-sell" />
              Stop Paper
            </button>
          )}

          {!entriesPaused ? (
            <button
              onClick={() => runAction('pause', () => autoTraderAPI.pause(), 'New entries paused')}
              disabled={!!busyAction}
              className="px-3 py-2 rounded-lg bg-hold-dim hover:bg-hold/25 text-hold border border-hold/40 text-xs font-semibold flex items-center gap-1.5"
            >
              <Pause className="w-3.5 h-3.5" />
              Pause Entries
            </button>
          ) : (
            <button
              onClick={() => runAction('resume', () => autoTraderAPI.resume(), 'New entries resumed')}
              disabled={!!busyAction}
              className="px-3 py-2 rounded-lg bg-buy-dim hover:bg-buy/25 text-buy border border-buy/40 text-xs font-semibold flex items-center gap-1.5"
            >
              <Play className="w-3.5 h-3.5" />
              Resume Entries
            </button>
          )}

          {!liveEnabled ? (
            <button
              onClick={() => {
                setLiveConfirmAck(false);
                setShowLiveModal(true);
              }}
              disabled={!!busyAction || killSwitchActive}
              className="px-3 py-2 rounded-lg bg-buy text-black hover:opacity-90 disabled:opacity-40 text-xs font-bold flex items-center gap-1.5"
            >
              <Power className="w-3.5 h-3.5" />
              Enable Live Trading
            </button>
          ) : (
            <button
              onClick={() =>
                runAction('live-disable', () => autoTraderAPI.liveDisable(), 'Live Autonomous Trading disabled')
              }
              disabled={!!busyAction}
              className="px-3 py-2 rounded-lg bg-sell-dim hover:bg-sell/30 text-sell border border-sell/40 text-xs font-bold flex items-center gap-1.5"
            >
              <Power className="w-3.5 h-3.5" />
              Disable Live
            </button>
          )}

          {!killSwitchActive ? (
            <button
              onClick={() =>
                runAction(
                  'emergency',
                  () => autoTraderAPI.emergency(),
                  'EMERGENCY KILL SWITCH TRIGGERED: Automation locked'
                )
              }
              disabled={!!busyAction}
              className="px-3 py-2 rounded-lg bg-sell text-white hover:opacity-90 text-xs font-bold flex items-center gap-1.5"
            >
              <ShieldAlert className="w-3.5 h-3.5" />
              Emergency Stop
            </button>
          ) : (
            <button
              onClick={() =>
                runAction(
                  'reset-ks',
                  () => riskAPI.resetKillSwitch(true),
                  'Kill switch reset by explicit authorization'
                )
              }
              disabled={!!busyAction}
              className="px-3 py-2 rounded-lg bg-hold text-black hover:opacity-90 text-xs font-bold flex items-center gap-1.5"
            >
              <Unlock className="w-3.5 h-3.5" />
              Authorize Kill-Switch Reset
            </button>
          )}
        </div>
      </div>

      {/* Feedback Banner */}
      <AnimatePresence>
        {banner && (
          <motion.div
            initial={{ opacity: 0, y: -6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -6 }}
            className={`px-4 py-3 rounded-xl border text-xs font-medium flex items-center justify-between ${
              banner.type === 'error'
                ? 'bg-sell-dim border-sell/40 text-sell'
                : 'bg-buy-dim border-buy/40 text-buy'
            }`}
          >
            <div className="flex items-center gap-2">
              {banner.type === 'error' ? (
                <AlertTriangle className="w-4 h-4 shrink-0" />
              ) : (
                <CheckCircle2 className="w-4 h-4 shrink-0" />
              )}
              <span>{banner.message}</span>
            </div>
            <button onClick={() => setBanner(null)} className="opacity-70 hover:opacity-100">
              <X className="w-4 h-4" />
            </button>
          </motion.div>
        )}
      </AnimatePresence>

      {/* SECTION A: Market Overview & Market Regime */}
      <div className="grid grid-cols-1 xl:grid-cols-4 gap-4">
        <div className="xl:col-span-3 bg-surface border border-border rounded-xl p-4">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-sm font-semibold text-white flex items-center gap-2">
              <Activity className="w-4 h-4 text-primary" />
              Market Overview (Indices, VIX & Sectors)
            </h2>
            <span className="text-[11px] text-gray-400">
              Feed: {mdStatus?.primary_source || 'groww'} | Stale Threshold: {mdStatus?.stale_threshold_sec || 60}s
            </span>
          </div>
          {indexCards.length === 0 ? (
            <p className="text-xs text-gray-400 py-4">No live index quotes available yet.</p>
          ) : (
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
              {indexCards.map((idx) => (
                <div
                  key={idx.symbol || idx.name}
                  className="bg-bg border border-border rounded-lg p-2.5 flex flex-col justify-between"
                >
                  <div className="flex items-center justify-between">
                    <span className="text-[11px] font-medium text-gray-400 truncate">{idx.name}</span>
                    <span className="text-[10px] text-gray-500 uppercase">{idx.category}</span>
                  </div>
                  <div className="mt-1 flex items-baseline justify-between">
                    <span className="text-sm font-mono font-bold text-white">{fmtNum(idx.last, 2)}</span>
                    <span
                      className={`text-[11px] font-mono font-semibold flex items-center ${
                        idx.is_up ? 'text-buy' : 'text-sell'
                      }`}
                    >
                      {idx.is_up ? <TrendingUp className="w-3 h-3 mr-0.5" /> : <TrendingDown className="w-3 h-3 mr-0.5" />}
                      {idx.change_pct >= 0 ? '+' : ''}
                      {fmtNum(idx.change_pct, 2)}%
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Market Regime Card */}
        <div className="bg-surface border border-border rounded-xl p-4 flex flex-col justify-between">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-white flex items-center gap-1.5">
              <CompassIcon />
              Market Regime
            </h2>
            <select
              value={regimeSymbol}
              onChange={(e) => setRegimeSymbol(e.target.value)}
              className="bg-bg border border-border rounded px-2 py-1 text-xs text-white"
            >
              <option value="NIFTY">NIFTY</option>
              <option value="BANKNIFTY">BANKNIFTY</option>
              <option value="RELIANCE">RELIANCE</option>
              <option value="TCS">TCS</option>
              <option value="HDFCBANK">HDFCBANK</option>
            </select>
          </div>
          {regimeData ? (
            <div className="mt-3 space-y-2">
              <div className="flex items-center justify-between">
                <span className="text-xs text-gray-400">Primary</span>
                <span className="px-2 py-0.5 rounded bg-primary-dim text-primary border border-primary/30 text-xs font-bold">
                  {regimeData.primary_regime}
                </span>
              </div>
              <div className="grid grid-cols-2 gap-2 text-xs">
                <div className="bg-bg border border-border rounded p-2">
                  <span className="text-[10px] text-gray-400 block">ADX(14)</span>
                  <span className="font-mono font-semibold text-white">{fmtNum(regimeData.adx, 1)}</span>
                </div>
                <div className="bg-bg border border-border rounded p-2">
                  <span className="text-[10px] text-gray-400 block">ATR %</span>
                  <span className="font-mono font-semibold text-white">{fmtNum(regimeData.atr_pct, 2)}%</span>
                </div>
              </div>
              <div className="text-[11px] text-gray-400">
                Suitable:{' '}
                <span className="text-gray-200 font-medium">
                  {(regimeData.suitable_strategies || []).join(', ') || 'None'}
                </span>
              </div>
            </div>
          ) : (
            <p className="text-xs text-gray-500 mt-3">Regime data unavailable</p>
          )}
        </div>
      </div>

      {/* SECTION E: Risk Dashboard Summary Strip */}
      <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-3">
        <MetricCard
          label="Broker Cash (Groww)"
          value={brokerConnected ? fmtINR(clearCash) : 'Disconnected'}
          sub={brokerConnected ? 'Live account cash' : 'Connect in Wallet tab'}
          tone={brokerConnected ? 'text-primary' : 'text-hold'}
        />
        <MetricCard
          label="Deployed Capital"
          value={fmtINR(riskMetrics.deployed_capital)}
          sub={`Max ${riskCfg.max_total_capital_deployed_pct || 80}%`}
        />
        <MetricCard
          label="Daily Live P&L"
          value={fmtINR(riskMetrics.daily_pnl)}
          tone={Number(riskMetrics.daily_pnl || 0) >= 0 ? 'text-buy' : 'text-sell'}
          sub={`Max loss ${fmtINR(riskCfg.max_daily_loss_inr)}`}
        />
        <MetricCard
          label="Remaining Risk Budget"
          value={fmtINR(riskMetrics.remaining_daily_risk_budget)}
          tone={Number(riskMetrics.remaining_daily_risk_budget || 0) > 0 ? 'text-buy' : 'text-sell'}
          sub={`${riskMetrics.consecutive_losses || 0} consec. losses`}
        />
        <MetricCard
          label="Live Open / Max"
          value={`${riskMetrics.open_positions_count || 0} / ${riskCfg.max_open_positions || 5}`}
          sub={`Drawdown ${fmtNum(riskMetrics.current_drawdown_pct, 2)}%`}
        />
        <MetricCard
          label="Paper Equity"
          value={fmtINR(paperStatus?.total_equity)}
          tone={Number(paperStatus?.config?.realized_pnl || 0) >= 0 ? 'text-primary' : 'text-sell'}
          sub={`Open: ${paperStatus?.open_count || 0} | Virtual`}
        />
        <MetricCard
          label="Kill Switch"
          value={killSwitchActive ? 'LOCKED' : entriesPaused ? 'PAUSED' : 'ARMED'}
          tone={killSwitchActive ? 'text-sell' : entriesPaused ? 'text-hold' : 'text-buy'}
          sub={brokerConnected ? 'Broker OK' : 'Broker Off'}
        />
      </div>

      {/* Navigation Tabs */}
      <div className="flex flex-wrap items-center gap-2 border-b border-border pb-2">
        {TABS.map((t) => {
          const Icon = t.icon;
          const active = activeTab === t.id;
          return (
            <button
              key={t.id}
              onClick={() => setActiveTab(t.id)}
              className={`px-3.5 py-2 rounded-lg text-xs font-semibold flex items-center gap-2 transition-colors ${
                active
                  ? 'bg-primary-dim text-primary border border-primary/40'
                  : 'bg-surface text-gray-400 hover:text-white border border-border'
              }`}
            >
              <Icon className="w-4 h-4" />
              <span>{t.label}</span>
              {typeof t.badge === 'number' && t.badge > 0 && (
                <span className="px-1.5 py-0.5 text-[10px] rounded-full bg-bg text-gray-200 border border-border">
                  {t.badge}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {/* TAB 1: SECTION B - AI Scanner */}
      {activeTab === 'scanner' && (
        <div className="bg-surface border border-border rounded-xl p-5 space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <div>
              <h3 className="text-base font-bold text-white flex items-center gap-2">
                <Zap className="w-4 h-4 text-primary" />
                AI & Multi-Strategy Market Scanner
              </h3>
              <p className="text-xs text-gray-400">
                Combines 15 scanner conditions, multi-timeframe alignment, classical/SMC patterns, regime filtering, XGBoost + BiLSTM ensemble, and minimum R:R gates.
              </p>
            </div>
            <div className="flex items-center gap-2">
              <select
                value={scannerTf}
                onChange={(e) => setScannerTf(e.target.value)}
                className="bg-bg border border-border rounded-lg px-2.5 py-1.5 text-xs text-white"
              >
                <option value="5m">5m</option>
                <option value="15m">15m</option>
                <option value="30m">30m</option>
                <option value="1h">1h</option>
                <option value="1d">1d</option>
              </select>
              <button
                onClick={() => runAction('paper-cycle', () => paperAPI.runCycle(), 'Paper cycle executed')}
                disabled={!!busyAction || !paperEnabled}
                className="px-3 py-1.5 rounded-lg bg-primary-dim hover:bg-primary/25 text-primary border border-primary/40 disabled:opacity-40 text-xs font-semibold"
              >
                Run Paper Cycle
              </button>
              <button
                onClick={() => runAction('live-cycle', () => autoTraderAPI.runCycle(), 'Live AutoTrader cycle executed')}
                disabled={!!busyAction || !liveEnabled}
                className="px-3 py-1.5 rounded-lg bg-buy-dim hover:bg-buy/25 text-buy border border-buy/40 disabled:opacity-40 text-xs font-semibold"
              >
                Run Live Cycle
              </button>
            </div>
          </div>

          {scannerData.opportunities?.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="border-b border-border text-gray-400 uppercase text-[11px]">
                    <th className="py-2.5 pr-3">Symbol</th>
                    <th className="py-2.5 px-2">Action</th>
                    <th className="py-2.5 px-2">Strategy / Regime</th>
                    <th className="py-2.5 px-2">Pattern</th>
                    <th className="py-2.5 px-2 font-mono">Price / Entry</th>
                    <th className="py-2.5 px-2 font-mono">SL / Target</th>
                    <th className="py-2.5 px-2 font-mono">R:R / Conf</th>
                    <th className="py-2.5 pl-2">Rationale & MTF</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/60">
                  {scannerData.opportunities.map((opp) => (
                    <tr key={opp.symbol} className="hover:bg-surface-hover/40 align-top">
                      <td className="py-3 pr-3 font-bold text-white">
                        <div>{opp.symbol}</div>
                        <div className="text-[10px] font-normal text-gray-400">{opp.timeframe || scannerTf}</div>
                      </td>
                      <td className="py-3 px-2">
                        <span
                          className={`px-2 py-0.5 rounded border text-[10px] font-bold inline-block ${
                            ACTION_BADGE[opp.action] || ACTION_BADGE['NO TRADE']
                          }`}
                        >
                          {opp.action}
                        </span>
                      </td>
                      <td className="py-3 px-2">
                        <div className="text-gray-200 font-medium">{opp.strategy || '--'}</div>
                        <div className="text-[10px] text-gray-400">{opp.regime || '--'}</div>
                      </td>
                      <td className="py-3 px-2 text-gray-300">
                        {(opp.detected_patterns || []).slice(0, 2).join(', ') || 'None confirmed'}
                      </td>
                      <td className="py-3 px-2 font-mono">
                        <div className="text-white">{fmtINR(opp.current_price)}</div>
                        <div className="text-[10px] text-gray-400">Entry {fmtINR(opp.entry)}</div>
                      </td>
                      <td className="py-3 px-2 font-mono">
                        <div className="text-sell">SL {fmtINR(opp.stop_loss)}</div>
                        <div className="text-buy">Tgt {fmtINR(opp.target)}</div>
                      </td>
                      <td className="py-3 px-2 font-mono">
                        <div className="text-white">{fmtNum(opp.risk_reward, 2)}x</div>
                        <div className="text-[10px] text-primary">{fmtNum((opp.confidence || 0) * 100, 0)}%</div>
                      </td>
                      <td className="py-3 pl-2 max-w-xs">
                        <div className="text-[11px] text-gray-300 line-clamp-2">
                          {(opp.reasons || opp.conditions || []).join(' • ') || 'Screened'}
                        </div>
                        {opp.mtf_conflicts?.length > 0 && (
                          <div className="text-[10px] text-hold mt-0.5">
                            Conflict: {opp.mtf_conflicts[0]}
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="bg-bg border border-border rounded-lg p-6 text-center text-xs text-gray-400">
              <Target className="w-6 h-6 text-gray-500 mx-auto mb-2" />
              Scanner returned <span className="text-white font-semibold">NO TRADE</span> candidates under current liquidity, MTF, and R:R gates.
              {scannerData.no_trade_symbols?.length > 0 && (
                <div className="mt-1 text-[11px] text-gray-500">
                  Evaluated & skipped: {scannerData.no_trade_symbols.join(', ')}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* TAB 2: SECTIONS C & D - Live/Paper Positions & Automatic Stop-Loss Manager */}
      {activeTab === 'positions' && (
        <div className="space-y-4">
          {/* Live Positions (C) */}
          <div className="bg-surface border border-border rounded-xl p-5 space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-base font-bold text-white">Live Broker Positions & Protective Stops</h3>
              <button
                onClick={() => runAction('reconcile', () => brokerAPI.reconcile(), 'Broker state reconciled')}
                disabled={!!busyAction}
                className="px-3 py-1.5 rounded-lg bg-surface-hover hover:bg-border text-xs font-medium text-gray-200 border border-border"
              >
                Reconcile with Groww
              </button>
            </div>
            {livePositions.length === 0 ? (
              <p className="text-xs text-gray-400 py-3">No open live positions tracked.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr className="border-b border-border text-gray-400 text-[11px] uppercase">
                      <th className="py-2 pr-3">Symbol / Side</th>
                      <th className="py-2 px-2 font-mono">Qty</th>
                      <th className="py-2 px-2 font-mono">Entry / LTP</th>
                      <th className="py-2 px-2 font-mono">Init -&gt; Prev -&gt; Curr SL</th>
                      <th className="py-2 px-2 font-mono">Target</th>
                      <th className="py-2 px-2">Broker SL Order</th>
                      <th className="py-2 px-2 font-mono">Unrealised P&L</th>
                      <th className="py-2 pl-2">Action</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {livePositions.map((p) => (
                      <tr key={p.trade_id} className="hover:bg-surface-hover/40">
                        <td className="py-2.5 pr-3">
                          <div className="font-bold text-white">{p.symbol}</div>
                          <div className="text-[10px] text-gray-400">
                            {p.action} • {p.product || 'MIS'} • {p.strategy || 'AUTO'}
                          </div>
                        </td>
                        <td className="py-2.5 px-2 font-mono text-white">
                          {p.remaining_quantity ?? p.quantity}
                        </td>
                        <td className="py-2.5 px-2 font-mono">
                          <div className="text-white">{fmtINR(p.entry_price)}</div>
                          <div className="text-[10px] text-gray-400">LTP {fmtINR(p.current_price)}</div>
                        </td>
                        <td className="py-2.5 px-2 font-mono">
                          <span className="text-gray-500">{fmtNum(p.initial_stop_loss)}</span>
                          {' -> '}
                          <span className="text-hold">{fmtNum(p.previous_stop_loss || p.initial_stop_loss)}</span>
                          {' -> '}
                          <span className="text-sell font-bold">{fmtNum(p.stop_loss)}</span>
                          {p.breakeven_done && <span className="ml-1 text-[10px] text-buy">[BE]</span>}
                          {p.partial_exit_done && <span className="ml-1 text-[10px] text-primary">[PT]</span>}
                        </td>
                        <td className="py-2.5 px-2 font-mono text-buy">{fmtINR(p.target)}</td>
                        <td className="py-2.5 px-2">
                          <div className="font-mono text-[11px] text-gray-200">{p.protective_order_id || 'MISSING'}</div>
                          <span className="text-[10px] text-gray-400">{p.protective_order_state || 'UNVERIFIED'}</span>
                        </td>
                        <td
                          className={`py-2.5 px-2 font-mono font-bold ${
                            Number(p.unrealized_pnl || 0) >= 0 ? 'text-buy' : 'text-sell'
                          }`}
                        >
                          {fmtINR(p.unrealized_pnl)}
                        </td>
                        <td className="py-2.5 pl-2">
                          <button
                            onClick={() =>
                              runAction(
                                `close-${p.trade_id}`,
                                () => autoTraderAPI.closeTrade(p.trade_id),
                                `Closed live trade ${p.symbol}`
                              )
                            }
                            disabled={!!busyAction}
                            className="px-2.5 py-1 rounded bg-sell-dim hover:bg-sell/30 text-sell border border-sell/40 text-[11px] font-semibold"
                          >
                            Exit Now
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* Paper Trading Positions (Isolated) */}
          <div className="bg-surface border border-border rounded-xl p-5 space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-base font-bold text-white">Isolated Paper Trading Positions</h3>
              <span className="text-xs text-gray-400">
                Virtual Cash: <strong className="text-primary font-mono">{fmtINR(paperStatus?.config?.virtual_cash)}</strong>
              </span>
            </div>
            {paperPositions.length === 0 ? (
              <p className="text-xs text-gray-400 py-2">No open paper positions.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr className="border-b border-border text-gray-400 text-[11px] uppercase">
                      <th className="py-2 pr-3">Symbol</th>
                      <th className="py-2 px-2 font-mono">Side / Qty</th>
                      <th className="py-2 px-2 font-mono">Entry / LTP</th>
                      <th className="py-2 px-2 font-mono">SL / Target</th>
                      <th className="py-2 px-2 font-mono">Unrealised P&L</th>
                      <th className="py-2 pl-2">Close</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {paperPositions.map((p) => (
                      <tr key={p.trade_id}>
                        <td className="py-2 pr-3 font-bold text-white">{p.symbol}</td>
                        <td className="py-2 px-2 font-mono text-gray-200">
                          {p.action} × {p.remaining_quantity ?? p.quantity}
                        </td>
                        <td className="py-2 px-2 font-mono text-gray-200">
                          {fmtINR(p.entry_price)} / {fmtINR(p.current_price)}
                        </td>
                        <td className="py-2 px-2 font-mono">
                          <span className="text-sell">{fmtINR(p.stop_loss)}</span> /{' '}
                          <span className="text-buy">{fmtINR(p.target)}</span>
                        </td>
                        <td
                          className={`py-2 px-2 font-mono font-bold ${
                            Number(p.unrealized_pnl || 0) >= 0 ? 'text-buy' : 'text-sell'
                          }`}
                        >
                          {fmtINR(p.unrealized_pnl)}
                        </td>
                        <td className="py-2 pl-2">
                          <button
                            onClick={() =>
                              runAction(
                                `close-paper-${p.trade_id}`,
                                () => paperAPI.close(p.trade_id),
                                `Closed paper trade ${p.symbol}`
                              )
                            }
                            className="px-2.5 py-1 rounded bg-surface-hover hover:bg-border text-xs text-gray-200 border border-border"
                          >
                            Close
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* SECTION D: Stop-Loss Modification Audit History */}
          <div className="bg-surface border border-border rounded-xl p-5 space-y-3">
            <h3 className="text-base font-bold text-white">Automatic Stop-Loss Modification History</h3>
            {slHistory.length === 0 ? (
              <p className="text-xs text-gray-400">No stop-loss modifications recorded yet.</p>
            ) : (
              <div className="overflow-x-auto max-h-64">
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr className="border-b border-border text-gray-400 text-[11px] uppercase">
                      <th className="py-2 pr-3">Time</th>
                      <th className="py-2 px-2">Symbol</th>
                      <th className="py-2 px-2 font-mono">Old SL -&gt; New SL</th>
                      <th className="py-2 px-2">Reason</th>
                      <th className="py-2 px-2">Broker Order ID</th>
                      <th className="py-2 pl-2">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {slHistory.slice(0, 25).map((h, i) => (
                      <tr key={h._id || i}>
                        <td className="py-2 pr-3 text-gray-400 font-mono text-[11px]">
                          {h.created_at ? new Date(h.created_at).toLocaleString() : '--'}
                        </td>
                        <td className="py-2 px-2 font-semibold text-white">{h.symbol}</td>
                        <td className="py-2 px-2 font-mono">
                          {fmtNum(h.old_stop_loss)} -&gt; <span className="text-primary">{fmtNum(h.new_stop_loss)}</span>
                        </td>
                        <td className="py-2 px-2 text-gray-300">{h.reason || '--'}</td>
                        <td className="py-2 px-2 font-mono text-[11px] text-gray-400">{h.broker_order_id || '--'}</td>
                        <td className="py-2 pl-2">
                          <span
                            className={`px-2 py-0.5 rounded text-[10px] font-semibold ${
                              h.status === 'CONFIRMED'
                                ? 'bg-buy-dim text-buy'
                                : 'bg-sell-dim text-sell'
                            }`}
                          >
                            {h.status || 'LOGGED'}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      )}

      {/* TAB 3: SECTION F - Execution Monitor */}
      {activeTab === 'execution' && (
        <div className="space-y-4">
          {/* Direct Real-Money Groww Order Ticket */}
          <div className="bg-surface border border-border rounded-xl p-5 space-y-3">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <div>
                <h3 className="text-base font-bold text-white">Direct Real-Money Groww Order Execution</h3>
                <p className="text-xs text-gray-400">
                  Submits real BUY/SELL orders directly to your connected Groww account using Groww funds/holdings and independent risk checks.
                </p>
              </div>
              <span className={`px-2.5 py-1 rounded-full text-[11px] font-bold border self-start ${brokerConnected ? 'bg-buy-dim text-buy border-buy/30' : 'bg-sell-dim text-sell border-sell/30'}`}>
                {brokerConnected ? `Groww Cash: ${fmtINR(clearCash)}` : 'Groww Disconnected'}
              </span>
            </div>
            <form onSubmit={handleSubmitDirectOrder} className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-2.5 text-xs">
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">Symbol</label>
                <input
                  value={manualOrder.symbol}
                  onChange={(e) => setManualOrder({ ...manualOrder, symbol: e.target.value.toUpperCase() })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white font-mono"
                />
              </div>
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">Side</label>
                <select
                  value={manualOrder.side}
                  onChange={(e) => setManualOrder({ ...manualOrder, side: e.target.value })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white"
                >
                  <option value="BUY">BUY</option>
                  <option value="SELL">SELL</option>
                </select>
              </div>
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">Qty</label>
                <input
                  type="number"
                  min="1"
                  value={manualOrder.quantity}
                  onChange={(e) => setManualOrder({ ...manualOrder, quantity: e.target.value })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white font-mono"
                />
              </div>
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">Product</label>
                <select
                  value={manualOrder.product}
                  onChange={(e) => setManualOrder({ ...manualOrder, product: e.target.value })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white"
                >
                  <option value="MIS">MIS</option>
                  <option value="CNC">CNC</option>
                </select>
              </div>
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">Order Type</label>
                <select
                  value={manualOrder.order_type}
                  onChange={(e) => setManualOrder({ ...manualOrder, order_type: e.target.value })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white"
                >
                  <option value="MARKET">MARKET</option>
                  <option value="LIMIT">LIMIT</option>
                </select>
              </div>
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">Limit Price</label>
                <input
                  type="number"
                  step="0.05"
                  disabled={manualOrder.order_type !== 'LIMIT'}
                  placeholder={manualOrder.order_type === 'LIMIT' ? 'Price' : 'Market'}
                  value={manualOrder.limit_price}
                  onChange={(e) => setManualOrder({ ...manualOrder, limit_price: e.target.value })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white font-mono disabled:opacity-40"
                />
              </div>
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">SL (opt)</label>
                <input
                  type="number"
                  step="0.05"
                  placeholder="Auto ATR"
                  value={manualOrder.stop_loss}
                  onChange={(e) => setManualOrder({ ...manualOrder, stop_loss: e.target.value })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white font-mono"
                />
              </div>
              <div className="flex items-end">
                <button
                  type="submit"
                  disabled={!brokerConnected || !!busyAction}
                  className={`w-full py-1.5 rounded font-bold disabled:opacity-40 ${
                    manualOrder.side === 'BUY' ? 'bg-buy text-black' : 'bg-sell text-white'
                  }`}
                >
                  {busyAction === 'direct-order' ? 'Sending...' : `Send ${manualOrder.side}`}
                </button>
              </div>
            </form>
          </div>

          <div className="bg-surface border border-border rounded-xl p-5 space-y-3">
            <h3 className="text-base font-bold text-white">Broker Order State Machine Monitor</h3>
            {brokerOrders.length === 0 ? (
              <p className="text-xs text-gray-400">No broker orders submitted yet.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr className="border-b border-border text-gray-400 text-[11px] uppercase">
                      <th className="py-2 pr-3">Order Ref / Broker ID</th>
                      <th className="py-2 px-2">Symbol / Side</th>
                      <th className="py-2 px-2">State</th>
                      <th className="py-2 px-2 font-mono">Qty / Fill Price</th>
                      <th className="py-2 px-2 font-mono">Latency</th>
                      <th className="py-2 px-2">Error / Reason</th>
                      <th className="py-2 pl-2">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {brokerOrders.slice(0, 40).map((o) => (
                      <tr key={o.order_reference_id || o.groww_order_id}>
                        <td className="py-2.5 pr-3 font-mono text-[11px]">
                          <div className="text-white">{o.order_reference_id}</div>
                          <div className="text-gray-400">{o.groww_order_id || 'Pending ID'}</div>
                        </td>
                        <td className="py-2.5 px-2">
                          <span className="font-bold text-white">{o.symbol}</span>{' '}
                          <span className="text-gray-400">({o.transaction_type} {o.order_type})</span>
                        </td>
                        <td className="py-2.5 px-2">
                          <span
                            className={`px-2 py-0.5 rounded border text-[10px] font-bold ${
                              STATE_BADGE[o.state] || STATE_BADGE.PENDING
                            }`}
                          >
                            {o.state}
                          </span>
                        </td>
                        <td className="py-2.5 px-2 font-mono text-gray-200">
                          {o.filled_quantity ?? 0}/{o.quantity} @ {fmtINR(o.average_fill_price || o.price)}
                        </td>
                        <td className="py-2.5 px-2 font-mono text-gray-400">
                          {o.latency_ms ? `${o.latency_ms} ms` : '--'}
                        </td>
                        <td className="py-2.5 px-2 text-sell text-[11px]">{o.rejection_reason || o.error_message || '--'}</td>
                        <td className="py-2.5 pl-2">
                          {['OPEN', 'PENDING', 'SUBMITTED', 'PARTIALLY_FILLED'].includes(o.state) && o.groww_order_id ? (
                            <button
                              onClick={() =>
                                runAction(
                                  `cancel-${o.groww_order_id}`,
                                  () => brokerAPI.cancelOrder(o.groww_order_id),
                                  `Cancel requested for ${o.groww_order_id}`
                                )
                              }
                              disabled={!!busyAction}
                              className="px-2 py-0.5 rounded bg-sell-dim text-sell border border-sell/30 text-[10px] font-bold hover:opacity-90"
                            >
                              Cancel
                            </button>
                          ) : (
                            <span className="text-gray-500 text-[10px]">--</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="bg-surface border border-border rounded-xl p-5 space-y-2">
              <h3 className="text-sm font-bold text-white">Closed Live & Paper Trade History</h3>
              <div className="overflow-y-auto max-h-64 divide-y divide-border/60 text-xs">
                {[...tradeHistory, ...paperHistory].slice(0, 20).map((t, idx) => (
                  <div key={t.trade_id || idx} className="py-2 flex items-center justify-between">
                    <div>
                      <span className="font-bold text-white">{t.symbol}</span>{' '}
                      <span className="text-[11px] text-gray-400">
                        ({t.mode || 'LIVE'} • {t.exit_reason || t.status})
                      </span>
                    </div>
                    <span
                      className={`font-mono font-bold ${
                        Number(t.realized_pnl ?? t.pnl ?? 0) >= 0 ? 'text-buy' : 'text-sell'
                      }`}
                    >
                      {fmtINR(t.realized_pnl ?? t.pnl ?? 0)}
                    </span>
                  </div>
                ))}
                {tradeHistory.length === 0 && paperHistory.length === 0 && (
                  <p className="text-xs text-gray-400 py-3">No closed trades yet.</p>
                )}
              </div>
            </div>

            <div className="bg-surface border border-border rounded-xl p-5 space-y-2">
              <h3 className="text-sm font-bold text-white flex items-center gap-1.5">
                <FileText className="w-4 h-4 text-primary" />
                Execution Audit Trail
              </h3>
              <div className="overflow-y-auto max-h-64 divide-y divide-border/60 text-xs">
                {autoLogs.slice(0, 25).map((log, i) => (
                  <div key={i} className="py-2 flex items-start justify-between gap-2">
                    <div>
                      <span className="font-semibold text-white">{log.symbol || log.event || 'SYSTEM'}</span>
                      <p className="text-[11px] text-gray-400">{log.reason || log.message || log.status}</p>
                    </div>
                    <span className="text-[10px] font-mono text-gray-500 shrink-0">
                      {log.timestamp ? new Date(log.timestamp).toLocaleTimeString() : ''}
                    </span>
                  </div>
                ))}
                {autoLogs.length === 0 && <p className="text-xs text-gray-400 py-3">No execution logs yet.</p>}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* TAB 4: Modular Strategies & Walk-Forward Backtester */}
      {activeTab === 'strategies' && (
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
          <div className="bg-surface border border-border rounded-xl p-5 space-y-3">
            <h3 className="text-base font-bold text-white">Modular Regime-Matched Strategies (7)</h3>
            <div className="space-y-2.5 max-h-[520px] overflow-y-auto pr-1">
              {strategies.map((s) => (
                <div key={s.strategy_id} className="bg-bg border border-border rounded-lg p-3 text-xs space-y-1">
                  <div className="flex items-center justify-between">
                    <span className="font-bold text-white">{s.name || s.strategy_id}</span>
                    <span className="px-2 py-0.5 rounded bg-primary-dim text-primary text-[10px] font-semibold">
                      Min R:R {s.min_rr}x | Max Exp {s.max_exposure_pct}%
                    </span>
                  </div>
                  <p className="text-gray-400 text-[11px]">{s.description}</p>
                  <div className="text-[10px] text-gray-500">
                    Regimes: {(s.suitable_regimes || []).join(', ')}
                  </div>
                </div>
              ))}
              {strategyPerf?.live_performance?.length > 0 && (
                <div className="pt-2 border-t border-border">
                  <h4 className="text-xs font-semibold text-gray-300 mb-2">Live Strategy Stats</h4>
                  {strategyPerf.live_performance.map((sp) => (
                    <div key={sp.strategy} className="flex justify-between text-xs py-1">
                      <span className="text-gray-300">{sp.strategy}</span>
                      <span className="font-mono text-white">
                        {sp.trades} trades | Win {sp.win_rate}% | {fmtINR(sp.net_pnl)}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div className="bg-surface border border-border rounded-xl p-5 space-y-4">
            <h3 className="text-base font-bold text-white">Walk-Forward Zero-Lookahead Backtester</h3>
            <form onSubmit={handleRunBacktest} className="grid grid-cols-2 sm:grid-cols-3 gap-2.5 text-xs">
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">Symbol</label>
                <input
                  value={btParams.symbol}
                  onChange={(e) => setBtParams({ ...btParams, symbol: e.target.value.toUpperCase() })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white"
                />
              </div>
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">Strategy</label>
                <select
                  value={btParams.strategy_id}
                  onChange={(e) => setBtParams({ ...btParams, strategy_id: e.target.value })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white"
                >
                  {(strategies.length
                    ? strategies.map((s) => s.strategy_id)
                    : [
                        'TREND_FOLLOWING',
                        'MOMENTUM_BREAKOUT',
                        'MEAN_REVERSION',
                        'PULLBACK',
                        'VWAP',
                        'VOLATILITY_BREAKOUT',
                        'MARKET_STRUCTURE',
                      ]
                  ).map((id) => (
                    <option key={id} value={id}>
                      {id}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">Timeframe</label>
                <select
                  value={btParams.timeframe}
                  onChange={(e) => setBtParams({ ...btParams, timeframe: e.target.value })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white"
                >
                  <option value="5m">5m</option>
                  <option value="15m">15m</option>
                  <option value="30m">30m</option>
                  <option value="1h">1h</option>
                  <option value="1d">1d</option>
                </select>
              </div>
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">Lookback Days</label>
                <input
                  type="number"
                  value={btParams.lookback_days}
                  onChange={(e) => setBtParams({ ...btParams, lookback_days: Number(e.target.value) })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white"
                />
              </div>
              <div>
                <label className="text-[10px] text-gray-400 block mb-1">Slippage (bps)</label>
                <input
                  type="number"
                  value={btParams.slippage_bps}
                  onChange={(e) => setBtParams({ ...btParams, slippage_bps: Number(e.target.value) })}
                  className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white"
                />
              </div>
              <div className="flex items-end">
                <button
                  type="submit"
                  disabled={!!busyAction}
                  className="w-full py-1.5 rounded bg-primary text-black font-bold hover:opacity-90 disabled:opacity-40"
                >
                  {busyAction === 'backtest' ? 'Running...' : 'Run Walk-Forward'}
                </button>
              </div>
            </form>

            {btResult?.metrics && (
              <div className="bg-bg border border-border rounded-lg p-3 space-y-2 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-bold text-white">
                    {btResult.symbol} • {btResult.strategy_id}
                  </span>
                  <span
                    className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                      btResult.eligible_for_paper_trading
                        ? 'bg-buy-dim text-buy'
                        : 'bg-sell-dim text-sell'
                    }`}
                  >
                    {btResult.eligible_for_paper_trading ? 'ELIGIBLE FOR PAPER' : 'FAILED VALIDATION GATE'}
                  </span>
                </div>
                <div className="grid grid-cols-3 sm:grid-cols-4 gap-2 font-mono">
                  <div>
                    <span className="text-[10px] text-gray-400 block">Net Profit</span>
                    <span className={btResult.metrics.net_profit >= 0 ? 'text-buy' : 'text-sell'}>
                      {fmtINR(btResult.metrics.net_profit)}
                    </span>
                  </div>
                  <div>
                    <span className="text-[10px] text-gray-400 block">Profit Factor</span>
                    <span className="text-white">{fmtNum(btResult.metrics.profit_factor)}</span>
                  </div>
                  <div>
                    <span className="text-[10px] text-gray-400 block">Sharpe / Sortino</span>
                    <span className="text-white">
                      {fmtNum(btResult.metrics.sharpe_ratio)} / {fmtNum(btResult.metrics.sortino_ratio)}
                    </span>
                  </div>
                  <div>
                    <span className="text-[10px] text-gray-400 block">Max DD / Trades</span>
                    <span className="text-sell">
                      {fmtNum(btResult.metrics.max_drawdown_pct)}% ({btResult.metrics.number_of_trades})
                    </span>
                  </div>
                </div>
              </div>
            )}

            {btHistory.length > 0 && (
              <div className="space-y-1.5 max-h-48 overflow-y-auto">
                <h4 className="text-xs font-semibold text-gray-400">Saved Backtests</h4>
                {btHistory.slice(0, 6).map((b, i) => (
                  <div key={b._id || i} className="flex justify-between text-xs bg-bg px-2.5 py-1.5 rounded border border-border">
                    <span className="text-white">
                      {b.symbol} • {b.strategy_id} ({b.timeframe})
                    </span>
                    <span className="font-mono text-gray-300">
                      PF {fmtNum(b.metrics?.profit_factor)} | Ret {fmtNum(b.metrics?.total_return_pct)}%
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* TAB 5: Risk Config, Alerts & Kill-Switch Events */}
      {activeTab === 'risk' && (
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
          <div className="bg-surface border border-border rounded-xl p-5 space-y-3">
            <h3 className="text-base font-bold text-white flex items-center gap-2">
              <Sliders className="w-4 h-4 text-primary" />
              Independent Risk Manager Configuration
            </h3>
            <form onSubmit={handleSaveRiskConfig} className="grid grid-cols-2 gap-3 text-xs">
              {[
                ['max_risk_per_trade_pct', 'Max Risk / Trade (%)'],
                ['max_daily_loss_inr', 'Max Daily Loss (INR)'],
                ['max_open_positions', 'Max Open Positions'],
                ['max_total_capital_deployed_pct', 'Max Deployed (%)'],
                ['max_symbol_exposure_pct', 'Max Symbol Exp (%)'],
                ['max_sector_exposure_pct', 'Max Sector Exp (%)'],
                ['max_order_value_inr', 'Max Order Value (INR)'],
                ['min_risk_reward', 'Min Risk / Reward'],
                ['max_consecutive_losses', 'Max Consec. Losses'],
                ['max_drawdown_pct', 'Max Drawdown (%)'],
                ['max_bid_ask_spread_pct', 'Max Spread (%)'],
                ['max_data_staleness_sec', 'Max Stale Data (sec)'],
              ].map(([key, label]) => (
                <div key={key}>
                  <label className="text-[11px] text-gray-400 block mb-1">{label}</label>
                  <input
                    type="number"
                    step="any"
                    value={riskForm[key] ?? ''}
                    onChange={(e) => setRiskForm({ ...riskForm, [key]: Number(e.target.value) })}
                    className="w-full bg-bg border border-border rounded px-2.5 py-1.5 text-white font-mono"
                  />
                </div>
              ))}
              <div className="col-span-2 pt-2">
                <button
                  type="submit"
                  disabled={!!busyAction}
                  className="px-4 py-2 rounded-lg bg-primary text-black font-bold hover:opacity-90 text-xs"
                >
                  Save Risk Controls
                </button>
              </div>
            </form>
          </div>

          <div className="space-y-4">
            <div className="bg-surface border border-border rounded-xl p-5 space-y-2">
              <h3 className="text-base font-bold text-white flex items-center gap-2">
                <Bell className="w-4 h-4 text-primary" />
                System & Trading Alerts ({unreadAlerts} unread)
              </h3>
              <div className="max-h-64 overflow-y-auto divide-y divide-border/60 text-xs">
                {alerts.length === 0 ? (
                  <p className="text-gray-400 py-3">No alerts triggered.</p>
                ) : (
                  alerts.map((a) => (
                    <div key={a.alert_id || a._id} className="py-2 flex items-start justify-between gap-2">
                      <div>
                        <div className="flex items-center gap-2">
                          <span
                            className={`text-[10px] font-bold uppercase ${
                              a.severity === 'CRITICAL'
                                ? 'text-sell'
                                : a.severity === 'WARNING'
                                ? 'text-hold'
                                : 'text-primary'
                            }`}
                          >
                            {a.event_type}
                          </span>
                          {!a.read && <span className="w-1.5 h-1.5 rounded-full bg-primary" />}
                        </div>
                        <p className="text-gray-300 text-[11px]">{a.message}</p>
                      </div>
                      {!a.read && a.alert_id && (
                        <button
                          onClick={() =>
                            runAction(`read-${a.alert_id}`, () => alertsAPI.markRead(a.alert_id), 'Marked alert read')
                          }
                          className="text-[10px] text-gray-400 hover:text-white shrink-0"
                        >
                          Mark read
                        </button>
                      )}
                    </div>
                  ))
                )}
              </div>
            </div>

            <div className="bg-surface border border-border rounded-xl p-5 space-y-2">
              <h3 className="text-sm font-bold text-white flex items-center gap-2">
                <Clock className="w-4 h-4 text-hold" />
                Recent Risk & Kill-Switch Events
              </h3>
              <div className="max-h-48 overflow-y-auto divide-y divide-border/60 text-xs">
                {riskEvents.length === 0 ? (
                  <p className="text-gray-400 py-2">No risk breaches recorded.</p>
                ) : (
                  riskEvents.slice(0, 15).map((ev, i) => (
                    <div key={ev._id || i} className="py-2">
                      <div className="flex justify-between">
                        <span className="font-semibold text-sell">{ev.event_type}</span>
                        <span className="text-[10px] text-gray-500 font-mono">
                          {ev.timestamp ? new Date(ev.timestamp).toLocaleString() : ''}
                        </span>
                      </div>
                      <p className="text-[11px] text-gray-300">{ev.details || ev.reason}</p>
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Explicit Live Trading Confirmation Modal (G / Section 14) */}
      <AnimatePresence>
        {showLiveModal && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4"
          >
            <motion.div
              initial={{ scale: 0.96, opacity: 0 }}
              animate={{ scale: 1, opacity: 1 }}
              exit={{ scale: 0.96, opacity: 0 }}
              className="bg-surface border border-sell/50 rounded-2xl max-w-lg w-full p-6 space-y-4"
            >
              <div className="flex items-start justify-between">
                <div className="flex items-center gap-2.5 text-sell">
                  <Lock className="w-5 h-5" />
                  <h3 className="text-lg font-bold text-white">Confirm Live Real-Money Autonomous Trading</h3>
                </div>
                <button onClick={() => setShowLiveModal(false)} className="text-gray-400 hover:text-white">
                  <X className="w-5 h-5" />
                </button>
              </div>

              <div className="bg-bg border border-border rounded-xl p-4 space-y-2 text-xs">
                <div className="flex justify-between">
                  <span className="text-gray-400">Broker Connection</span>
                  <span className={brokerConnected ? 'text-buy font-bold' : 'text-sell font-bold'}>
                    {brokerConnected ? 'Groww Connected' : 'NOT CONNECTED'}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-gray-400">Available Broker Cash</span>
                  <span className="text-white font-mono font-bold">{fmtINR(clearCash)}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-gray-400">Max Risk / Trade</span>
                  <span className="text-white font-mono">{riskCfg.max_risk_per_trade_pct ?? 1.0}%</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-gray-400">Max Daily Loss Limit</span>
                  <span className="text-sell font-mono">{fmtINR(riskCfg.max_daily_loss_inr ?? 2000)}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-gray-400">Reconciliation Status</span>
                  <span className={reconciliationBlocked ? 'text-sell font-bold' : 'text-buy font-bold'}>
                    {reconciliationBlocked ? 'BLOCKED (Resolve first)' : 'VERIFIED'}
                  </span>
                </div>
              </div>

              <label className="flex items-start gap-2.5 text-xs text-gray-300 cursor-pointer">
                <input
                  type="checkbox"
                  checked={liveConfirmAck}
                  onChange={(e) => setLiveConfirmAck(e.target.checked)}
                  className="mt-0.5 accent-primary"
                />
                <span>
                  I confirm I understand real NSE/BSE orders will be submitted to my Groww account using real funds,
                  subject to broker API terms, SEBI/exchange rules, and configured risk limits.
                </span>
              </label>

              <div className="flex justify-end gap-2 pt-2">
                <button
                  onClick={() => setShowLiveModal(false)}
                  className="px-4 py-2 rounded-lg bg-surface-hover text-xs text-gray-200 border border-border"
                >
                  Cancel
                </button>
                <button
                  onClick={handleEnableLive}
                  disabled={!liveConfirmAck || !brokerConnected || reconciliationBlocked || !!busyAction}
                  className="px-4 py-2 rounded-lg bg-buy text-black font-bold text-xs disabled:opacity-40"
                >
                  Confirm & Enable Live Mode
                </button>
              </div>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

function CompassIcon() {
  return <Activity className="w-4 h-4 text-primary" />;
}

function MetricCard({ label, value, sub, tone = 'text-white' }) {
  return (
    <div className="bg-surface border border-border rounded-xl p-3">
      <div className="text-[11px] text-gray-400 truncate">{label}</div>
      <div className={`text-base font-mono font-bold mt-1 truncate ${tone}`}>{value}</div>
      {sub && <div className="text-[10px] text-gray-500 mt-0.5 truncate">{sub}</div>}
    </div>
  );
}
