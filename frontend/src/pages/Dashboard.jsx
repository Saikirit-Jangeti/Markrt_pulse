import { useState, useEffect, useCallback, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { stockAPI, walletAPI, autoTraderAPI, riskAPI, paperAPI } from '../services/api';
import { useAuth } from '../context/AuthContext';
import StockCard from '../components/StockCard';
import { useLivePrices } from '../hooks/Useliveprices';
import { motion, AnimatePresence } from 'framer-motion';
import {
  TrendingUp, TrendingDown, ChevronRight, Activity,
  PieChart, Plus, X, Wallet, IndianRupee, CheckCircle,
  RefreshCw, BarChart2, ChevronUp, ChevronDown
} from 'lucide-react';

const API_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000';

// ── Add Money Modal ──────────────────────────────────────────────────────────
function AddMoneyModal({ onClose, onAdd }) {
  const [amount, setAmount] = useState('');
  const [done, setDone] = useState(false);
  const presets = [1000, 5000, 10000, 25000, 50000];

  const handleAdd = () => {
    const val = parseFloat(amount);
    if (!val || val <= 0) return;
    onAdd(val);
    setDone(true);
    setTimeout(onClose, 1200);
  };

  return (
    <div className="fixed inset-0 bg-black/80 backdrop-blur-sm z-50 flex items-end md:items-center justify-center">
      <motion.div
        initial={{ opacity: 0, y: 80 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: 80 }}
        className="bg-surface w-full md:max-w-sm rounded-t-3xl md:rounded-3xl p-6 border border-border shadow-2xl"
      >
        {done ? (
          <div className="flex flex-col items-center py-8 gap-4">
            <CheckCircle size={52} className="text-buy" />
            <p className="text-xl font-bold text-buy">₹{parseFloat(amount).toLocaleString('en-IN')} Added!</p>
          </div>
        ) : (
          <>
            <div className="flex items-center justify-between mb-5">
              <h3 className="text-xl font-bold flex items-center gap-2"><Wallet size={20} className="text-primary" /> Add Money</h3>
              <button onClick={onClose} className="p-2 rounded-full hover:bg-surface-hover"><X size={18} /></button>
            </div>
            <div className="flex flex-wrap gap-2 mb-4">
              {presets.map(p => (
                <button key={p} onClick={() => setAmount(p.toString())}
                  className={`px-3 py-1.5 rounded-lg text-sm font-semibold border transition-all
                    ${amount === p.toString() ? 'bg-primary text-black border-primary' : 'bg-bg border-border text-text-secondary hover:border-primary hover:text-primary'}`}>
                  ₹{p.toLocaleString('en-IN')}
                </button>
              ))}
            </div>
            <div className="relative mb-5">
              <IndianRupee size={18} className="absolute left-4 top-1/2 -translate-y-1/2 text-text-secondary" />
              <input type="number" autoFocus min="1"
                className="w-full bg-bg border-2 border-border focus:border-primary rounded-xl pl-10 pr-4 py-4 text-2xl font-mono text-white focus:outline-none transition-all"
                placeholder="Enter amount" value={amount} onChange={e => setAmount(e.target.value)} />
            </div>
            <button onClick={handleAdd} disabled={!amount || parseFloat(amount) <= 0}
              className="w-full bg-primary hover:bg-[#00b889] text-black font-bold text-lg py-4 rounded-xl transition-all active:scale-95 disabled:opacity-40">
              Add ₹{amount ? parseFloat(amount).toLocaleString('en-IN') : '0'}
            </button>
          </>
        )}
      </motion.div>
    </div>
  );
}

// ── Single Index Card ────────────────────────────────────────────────────────
function IndexCard({ index }) {
  const isUp = index.is_up;
  return (
    <motion.div whileHover={{ y: -3 }} transition={{ type: 'spring', stiffness: 400, damping: 25 }}
      className={`card p-4 border transition-colors ${isUp ? 'hover:border-buy/40' : 'hover:border-sell/40'}`}>
      <p className="text-xs text-text-secondary font-semibold uppercase tracking-wider mb-2 truncate">{index.name}</p>
      <motion.p key={index.last} animate={{ opacity: [0.7, 1] }} transition={{ duration: 0.25 }}
        className="text-xl font-bold font-mono tracking-tight">
        {index.last?.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
      </motion.p>
      <div className={`flex items-center gap-1 mt-1.5 text-xs font-bold ${isUp ? 'text-buy' : 'text-sell'}`}>
        {isUp ? <TrendingUp size={12} /> : <TrendingDown size={12} />}
        <span>{isUp ? '+' : ''}{index.change?.toFixed(2)}</span>
        <span className="opacity-70">({isUp ? '+' : ''}{index.change_pct?.toFixed(2)}%)</span>
      </div>
      {/* 52-Week range bar */}
      {index.year_high && index.year_low && (
        <div className="mt-3">
          <div className="flex justify-between text-[10px] text-text-secondary mb-1 font-mono">
            <span>{index.year_low?.toLocaleString('en-IN')}</span>
            <span>{index.year_high?.toLocaleString('en-IN')}</span>
          </div>
          <div className="w-full h-1 bg-border rounded-full overflow-hidden">
            <div className={`h-full rounded-full ${isUp ? 'bg-buy' : 'bg-sell'}`}
              style={{ width: `${Math.min(100, Math.max(4, ((index.last - index.year_low) / (index.year_high - index.year_low)) * 100))}%` }} />
          </div>
        </div>
      )}
    </motion.div>
  );
}

// ── Market Indices Section ───────────────────────────────────────────────────
function IndicesSection() {
  const [indices, setIndices]       = useState([]);
  const [loading, setLoading]       = useState(true);
  const [marketOpen, setMarketOpen] = useState(false);
  const [lastUpdated, setLastUpdated] = useState(null);
  const [activeTab, setActiveTab]   = useState('Broad Market');
  const [refreshing, setRefreshing] = useState(false);
  const timerRef = useRef(null);

  const fetchIndices = useCallback(async (silent = false) => {
    silent ? setRefreshing(true) : setLoading(true);
    try {
      const res = await fetch(`${API_URL}/indices`);
      const data = await res.json();
      setIndices(data.indices || []);
      setMarketOpen(data.market_open);
      setLastUpdated(data.updated_at);
    } catch (err) {
      console.error('[indices]', err);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    fetchIndices();
    timerRef.current = setInterval(() => fetchIndices(true), 60000);
    return () => clearInterval(timerRef.current);
  }, [fetchIndices]);

  const categories = [...new Set(indices.map(i => i.category))];
  const filtered   = indices.filter(i => i.category === activeTab);
  const advancing  = indices.filter(i => i.is_up).length;
  const declining  = indices.length - advancing;

  return (
    <section>
      {/* Header row */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4">
        <div className="flex items-center gap-3">
          <h3 className="text-lg font-bold flex items-center gap-2">
            <BarChart2 size={20} className="text-primary" /> Market Indices
          </h3>
          <div className={`flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-bold border
            ${marketOpen ? 'bg-buy-dim border-buy/30 text-buy' : 'bg-surface border-border text-text-secondary'}`}>
            <div className={`w-1.5 h-1.5 rounded-full ${marketOpen ? 'bg-buy animate-pulse' : 'bg-text-secondary'}`} />
            {marketOpen ? 'Market Open' : 'Market Closed'}
          </div>
        </div>
        <div className="flex items-center gap-3">
          {indices.length > 0 && (
            <div className="flex items-center gap-2 text-xs font-semibold">
              <span className="text-buy  flex items-center gap-0.5"><ChevronUp   size={13} />{advancing} Adv</span>
              <span className="text-border">|</span>
              <span className="text-sell flex items-center gap-0.5"><ChevronDown size={13} />{declining} Dec</span>
            </div>
          )}
          <button onClick={() => fetchIndices(true)} disabled={refreshing}
            className="p-1.5 rounded-lg hover:bg-surface-hover text-text-secondary hover:text-primary transition-colors" title="Refresh">
            <RefreshCw size={15} className={refreshing ? 'animate-spin' : ''} />
          </button>
        </div>
      </div>

      {/* Category tabs */}
      <div className="flex gap-2 mb-4 overflow-x-auto hide-scrollbar pb-1">
        {categories.map(cat => (
          <button key={cat} onClick={() => setActiveTab(cat)}
            className={`px-4 py-1.5 rounded-full text-xs font-bold whitespace-nowrap transition-all border
              ${activeTab === cat
                ? 'bg-primary text-black border-primary'
                : 'bg-surface border-border text-text-secondary hover:border-primary/50'}`}>
            {cat}
          </button>
        ))}
      </div>

      {/* Index cards grid */}
      {loading ? (
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-4">
          {[...Array(8)].map((_, i) => <div key={i} className="card h-32 animate-pulse bg-surface-hover" />)}
        </div>
      ) : filtered.length === 0 ? (
        <div className="card p-8 text-center text-text-secondary text-sm">
          Unable to load index data. Make sure the backend is running and <code className="text-primary">/indices</code> endpoint is registered in <code>main.py</code>.
        </div>
      ) : (
        <motion.div layout className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-4">
          {filtered.map(idx => <IndexCard key={idx.key} index={idx} />)}
        </motion.div>
      )}

      {lastUpdated && (
        <p className="text-[10px] text-text-secondary mt-3 text-right font-mono opacity-60">
          Last updated: {new Date(lastUpdated).toLocaleTimeString('en-IN')}
        </p>
      )}
    </section>
  );
}

// ── Main Dashboard ───────────────────────────────────────────────────────────
export default function Dashboard() {
  const { balance, addBalance } = useAuth();
  const navigate = useNavigate();
  const [overview, setOverview]   = useState(null);
  const [stocks, setStocks]       = useState([]);
  const [brokerWallet, setBrokerWallet] = useState(null);
  const [autoStatus, setAutoStatus] = useState(null);
  const [riskStatus, setRiskStatus] = useState(null);
  const [paperStatus, setPaperStatus] = useState(null);
  const [loading, setLoading]     = useState(true);
  const [showAddMoney, setShowAddMoney] = useState(false);

  const fetchData = useCallback(async () => {
    try {
      // Load core stock overview immediately so Dashboard renders without waiting on broker/risk
      const [overviewRes, stocksRes] = await Promise.all([
        stockAPI.getOverview(),
        stockAPI.getAll({ limit: 12 }),
      ]);
      setOverview(overviewRes.data);
      setStocks(stocksRes.data.stocks || []);
    } catch (err) {
      console.error('Dashboard fetch error:', err);
    } finally {
      setLoading(false);
    }

    // Hydrate optional broker/mode/risk badges asynchronously in the background
    Promise.allSettled([
      walletAPI.get(),
      autoTraderAPI.status(),
      riskAPI.status(),
      paperAPI.status(),
    ]).then((results) => {
      const val = (i) => (results[i].status === 'fulfilled' ? results[i].value.data : null);
      setBrokerWallet(val(0));
      setAutoStatus(val(1));
      setRiskStatus(val(2));
      setPaperStatus(val(3));
    });
  }, []);

  useEffect(() => { fetchData(); }, [fetchData]);

  const stockSymbols = stocks.map(s => s.symbol);
  const { prices: livePrices, isLive } = useLivePrices(stockSymbols);

  const moverSymbols = [
    ...(overview?.top_gainers?.map(s => s.symbol) || []),
    ...(overview?.top_losers?.map(s => s.symbol)  || []),
  ];
  const { prices: moverPrices } = useLivePrices(moverSymbols);

  if (loading) {
    return (
      <div className="flex h-[60vh] items-center justify-center">
        <div className="w-8 h-8 rounded-full border-2 border-primary border-t-transparent animate-spin" />
      </div>
    );
  }

  return (
    <div className="space-y-8 pb-10">

      {/* Live Broker, Mode & Trading Overview */}
      <section>
        <div className="card bg-gradient-to-br from-surface to-bg border-border relative overflow-hidden p-6 md:p-8">
          <div className="absolute top-0 right-0 w-64 h-64 bg-primary/5 rounded-full blur-3xl -mr-20 -mt-20 pointer-events-none" />
          <div className="flex flex-col md:flex-row md:items-end justify-between gap-6 relative z-10">
            <div>
              <div className="flex flex-wrap items-center gap-2 mb-2">
                <p className="text-sm font-medium text-text-secondary flex items-center gap-2">
                  <PieChart size={16} />
                  {brokerWallet?.connected ? 'Live Groww Available Funds' : 'Paper / App Balance'}
                </p>
                <span className={`px-2 py-0.5 text-[10px] font-bold rounded-full border ${
                  brokerWallet?.connected && !brokerWallet?.token_expired
                    ? 'bg-buy-dim border-buy/30 text-buy'
                    : 'bg-surface border-border text-text-secondary'
                }`}>
                  {brokerWallet?.connected ? (brokerWallet?.token_expired ? 'GROWW TOKEN EXPIRED' : 'GROWW CONNECTED') : 'GROWW DISCONNECTED'}
                </span>
                <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-primary-dim border border-primary/30 text-primary uppercase">
                  Mode: {autoStatus?.live_enabled ? 'LIVE' : paperStatus?.config?.enabled ? 'PAPER' : (autoStatus?.operating_mode || 'ANALYSIS')}
                </span>
              </div>
              <motion.h2 key={brokerWallet?.wallet?.clear_cash ?? balance} initial={{ opacity: 0.7 }} animate={{ opacity: 1 }}
                className="text-4xl md:text-5xl font-bold tracking-tight text-white font-mono">
                ₹{Number(brokerWallet?.connected ? (brokerWallet?.wallet?.clear_cash ?? 0) : balance).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
              </motion.h2>
              <div className="flex flex-wrap items-center gap-3 mt-3 text-xs text-text-secondary">
                <div className={`flex items-center gap-1 px-2.5 py-1 rounded-full font-bold
                  ${isLive ? 'bg-buy-dim text-buy' : 'bg-surface text-text-secondary'}`}>
                  <div className={`w-1.5 h-1.5 rounded-full ${isLive ? 'bg-buy animate-pulse' : 'bg-text-secondary'}`} />
                  {isLive ? 'Live Prices' : 'Loading prices...'}
                </div>
                <span>Open Positions: <strong className="text-white font-mono">{riskStatus?.metrics?.open_positions_count ?? 0}</strong></span>
                <span>Used Margin: <strong className="text-white font-mono">₹{Number(brokerWallet?.wallet?.net_margin_used ?? riskStatus?.metrics?.deployed_capital ?? 0).toLocaleString('en-IN')}</strong></span>
                <span>Today P&amp;L: <strong className={`font-mono ${Number(riskStatus?.metrics?.daily_pnl ?? 0) >= 0 ? 'text-buy' : 'text-sell'}`}>₹{Number(riskStatus?.metrics?.daily_pnl ?? 0).toLocaleString('en-IN')}</strong></span>
              </div>
            </div>
            <div className="flex flex-wrap gap-3">
              <button onClick={() => navigate('/auto-trader')} className="btn-primary py-2.5 px-5 flex items-center gap-2">
                Control Centre
              </button>
              <button onClick={() => navigate('/wallet')} className="btn-secondary py-2.5 px-5">
                Groww Wallet
              </button>
              <button onClick={() => navigate('/portfolio')} className="btn-secondary py-2.5 px-5">
                Portfolio
              </button>
              <button onClick={() => setShowAddMoney(true)} className="btn-secondary py-2.5 px-4 flex items-center gap-1.5">
                <Plus size={16} /> App Top-up
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* Real Market Indices */}
      <IndicesSection />

      {/* Top Movers */}
      {overview && (
        <section>
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-lg font-bold flex items-center gap-2">
              <Activity size={18} className="text-primary" /> Top Movers
            </h3>
          </div>
          <div className="flex gap-4 overflow-x-auto pb-4 hide-scrollbar snap-x">
            {overview.top_gainers?.map(s => {
              const live = moverPrices[s.symbol];
              const price = live?.current_price ?? s.current_price;
              const pct   = live?.price_change_pct ?? s.price_change_pct;
              return (
                <div key={s.symbol} onClick={() => navigate(`/stock/${s.symbol}`)}
                  className="card min-w-[160px] flex-shrink-0 cursor-pointer snap-start hover:border-buy/40 transition-colors">
                  <p className="font-bold text-sm truncate">{s.symbol}</p>
                  <motion.p key={price} animate={{ opacity: [0.7, 1] }} className="text-lg font-semibold mt-2 font-mono">
                    ₹{price?.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                  </motion.p>
                  <p className="text-xs text-buy font-bold mt-1 flex items-center gap-1">
                    <TrendingUp size={12} /> +{pct?.toFixed(2)}%
                  </p>
                </div>
              );
            })}
            {overview.top_losers?.slice(0, 3).map(s => {
              const live = moverPrices[s.symbol];
              const price = live?.current_price ?? s.current_price;
              const pct   = live?.price_change_pct ?? s.price_change_pct;
              return (
                <div key={s.symbol} onClick={() => navigate(`/stock/${s.symbol}`)}
                  className="card min-w-[160px] flex-shrink-0 cursor-pointer snap-start hover:border-sell/40 transition-colors">
                  <p className="font-bold text-sm truncate">{s.symbol}</p>
                  <motion.p key={price} animate={{ opacity: [0.7, 1] }} className="text-lg font-semibold mt-2 font-mono">
                    ₹{price?.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                  </motion.p>
                  <p className="text-xs text-sell font-bold mt-1 flex items-center gap-1">
                    <TrendingDown size={12} /> {pct?.toFixed(2)}%
                  </p>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Highly Recommended */}
      <section>
        <div className="flex items-center justify-between mb-4">
          <h3 className="text-lg font-bold">Highly Recommended</h3>
          <button onClick={() => navigate('/explore')} className="text-sm text-primary font-medium hover:underline flex items-center">
            View all <ChevronRight size={16} />
          </button>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
          {stocks.map(stock => (
            <StockCard key={stock.symbol} stock={stock} livePrice={livePrices[stock.symbol]} />
          ))}
        </div>
      </section>

      {/* Add Money Modal */}
      <AnimatePresence>
        {showAddMoney && (
          <AddMoneyModal
            onClose={() => setShowAddMoney(false)}
            onAdd={(amount) => { addBalance(amount); setShowAddMoney(false); }}
          />
        )}
      </AnimatePresence>
    </div>
  );
}