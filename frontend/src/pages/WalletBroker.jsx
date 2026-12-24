import { useState, useEffect, useCallback } from 'react';
import { motion } from 'framer-motion';
import {
  Wallet, Plus, Link2, Unlink, RefreshCw, ShieldCheck,
  AlertCircle, ExternalLink, CheckCircle2, KeyRound,
  Briefcase, TrendingUp, ListOrdered, Smartphone, Building2
} from 'lucide-react';
import { brokerAPI, walletAPI } from '../services/api';

const fmt = (n) =>
  n != null
    ? Number(n).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    : '0.00';

export default function WalletBroker() {
  const [walletData, setWalletData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [activeTab, setActiveTab] = useState('holdings'); // holdings | positions | orders
  const [showAddFundsGuide, setShowAddFundsGuide] = useState(false);
  const [msg, setMsg] = useState(null);
  const [err, setErr] = useState(null);

  // Groww Connect form
  const [authMode, setAuthMode] = useState('apikey'); // 'token' | 'apikey'
  const [accessToken, setAccessToken] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [apiSecret, setApiSecret] = useState('');
  const [totp, setTotp] = useState('');
  const [connecting, setConnecting] = useState(false);

  const loadWallet = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const res = await walletAPI.get();
      setWalletData(res.data);
    } catch (e) {
      setErr(e.response?.data?.detail || 'Failed to load live Groww wallet');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadWallet();
  }, [loadWallet]);

  const handleSyncGroww = async () => {
    setSyncing(true);
    setErr(null);
    setMsg(null);
    try {
      await brokerAPI.sync();
      await loadWallet();
      setMsg('Live Groww Wallet balance, holdings, positions, and orders synced.');
    } catch (e) {
      setErr(e.response?.data?.detail || 'Groww sync failed');
    } finally {
      setSyncing(false);
    }
  };

  const handleConnectGroww = async (e) => {
    e.preventDefault();
    setConnecting(true);
    setErr(null);
    setMsg(null);
    try {
      const payload =
        authMode === 'token'
          ? { access_token: accessToken }
          : { api_key: apiKey, api_secret: apiSecret || undefined, totp: totp || undefined };
      const res = await brokerAPI.connect(payload);
      setMsg(res.data.message);
      setAccessToken('');
      setApiSecret('');
      setTotp('');
      await loadWallet();
    } catch (e) {
      setErr(e.response?.data?.detail || 'Groww connection failed');
    } finally {
      setConnecting(false);
    }
  };

  const handleDisconnectGroww = async () => {
    setErr(null);
    setMsg(null);
    try {
      const res = await brokerAPI.disconnect();
      setMsg(res.data.message);
      await loadWallet();
    } catch (e) {
      setErr(e.response?.data?.detail || 'Failed to disconnect Groww');
    }
  };

  const handleSellHoldingOrPos = async (symbol, quantity, product = 'CNC') => {
    if (!quantity || quantity <= 0) return;
    if (!window.confirm(`Submit real Groww MARKET SELL for ${quantity} ${symbol} (${product})?`)) return;
    setSyncing(true);
    setErr(null);
    setMsg(null);
    try {
      const res = await brokerAPI.sellPosition({ symbol, quantity: Number(quantity), product, order_type: 'MARKET' });
      setMsg(res.data?.message || `Real SELL order submitted for ${symbol}`);
      await loadWallet();
    } catch (e) {
      setErr(e.response?.data?.detail || `Failed to submit Groww SELL order for ${symbol}`);
    } finally {
      setSyncing(false);
    }
  };

  const handleCancelGrowwOrder = async (orderId) => {
    if (!orderId) return;
    setSyncing(true);
    setErr(null);
    setMsg(null);
    try {
      await brokerAPI.cancelOrder(orderId);
      setMsg(`Cancel requested for Groww Order ${orderId}`);
      await loadWallet();
    } catch (e) {
      setErr(e.response?.data?.detail || `Failed to cancel Groww order ${orderId}`);
    } finally {
      setSyncing(false);
    }
  };

  if (loading && !walletData) {
    return (
      <div className="flex items-center justify-center h-64 text-text-secondary">
        Connecting to Groww Wallet...
      </div>
    );
  }

  const connected = Boolean(walletData?.connected);
  const w = walletData?.wallet || {};
  const holdings = walletData?.holdings || [];
  const positions = walletData?.positions || [];
  const orders = walletData?.orders || [];

  return (
    <div className="space-y-6">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight flex items-center gap-2">
            <Wallet className="text-primary" size={26} /> Groww Real-Money Wallet
          </h1>
          <p className="text-sm text-text-secondary mt-1">
            Live Groww brokerage funds, holdings, and orders used directly by Autonomous Trading. No paper money.
          </p>
        </div>
        {connected && (
          <button
            onClick={handleSyncGroww}
            disabled={syncing}
            className="flex items-center gap-2 px-4 py-2 rounded-xl bg-surface border border-border hover:bg-surface-hover text-sm font-medium self-start disabled:opacity-50"
          >
            <RefreshCw size={15} className={syncing ? 'animate-spin' : ''} />
            {syncing ? 'Syncing Groww...' : 'Sync Live Balance'}
          </button>
        )}
      </div>

      {msg && (
        <div className="p-3.5 rounded-xl bg-buy-dim border border-buy/30 text-buy text-sm flex items-center gap-2">
          <CheckCircle2 size={17} /> {msg}
        </div>
      )}
      {err && (
        <div className="p-3.5 rounded-xl bg-sell-dim border border-sell/30 text-sell text-sm flex items-center gap-2">
          <AlertCircle size={17} /> {err}
        </div>
      )}

      {/* Real-Money & Regulatory Info Banner */}
      <div className="p-4 rounded-2xl bg-surface border border-border flex flex-col md:flex-row md:items-center justify-between gap-3">
        <div className="flex items-start gap-3">
          <ShieldCheck className="text-primary shrink-0 mt-0.5" size={20} />
          <div className="text-xs text-text-secondary leading-relaxed">
            <span className="text-text-primary font-semibold">Live Groww Funds Only:</span>{' '}
            Your Autonomous Trader uses <span className="text-text-primary font-medium">only the real cash available in your connected Groww Wallet</span>.
            Per SEBI &amp; Groww Trading API rules, UPI/NetBanking deposits are completed directly in Groww&apos;s secure portal and instantly reflect here when synced.
          </div>
        </div>
        <button
          onClick={() => setShowAddFundsGuide(true)}
          className="shrink-0 inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-primary text-black text-xs font-bold hover:opacity-90"
        >
          <Plus size={14} /> Add Money to Groww
        </button>
      </div>

      {/* Main Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* LIVE GROWW WALLET BALANCE */}
        <motion.div
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          className="lg:col-span-2 bg-surface border border-border rounded-2xl p-6 space-y-5"
        >
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
            <div>
              <span className="text-xs font-mono uppercase tracking-wider text-primary bg-primary-dim px-2.5 py-1 rounded-full">
                {connected ? 'Live Groww Wallet' : 'Wallet Disconnected'}
              </span>
              <h2 className="text-4xl font-bold font-mono mt-3">
                {connected ? `₹${fmt(w.clear_cash)}` : '—'}
              </h2>
              <p className="text-xs text-text-secondary mt-1">
                {connected
                  ? 'Available Clear Cash in Groww for Autonomous & Manual Orders'
                  : 'Connect your Groww Trading API on the right to load your real wallet balance.'}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                onClick={() => setShowAddFundsGuide(true)}
                className="flex items-center gap-1.5 px-4 py-2.5 rounded-xl bg-primary text-black text-xs font-bold hover:opacity-90"
              >
                <Plus size={15} /> Add Funds (UPI / Bank)
              </button>
              {connected && (
                <button
                  onClick={handleSyncGroww}
                  disabled={syncing}
                  className="flex items-center gap-1.5 px-4 py-2.5 rounded-xl bg-bg border border-border hover:bg-surface-hover text-xs font-semibold"
                >
                  <RefreshCw size={14} className={syncing ? 'animate-spin' : ''} /> Verify Deposit
                </button>
              )}
            </div>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div className="bg-bg border border-border rounded-xl p-3.5">
              <p className="text-[11px] text-text-secondary">Intraday (MIS) Cash</p>
              <p className="text-base font-bold font-mono mt-1 text-buy">
                {connected ? `₹${fmt(w.mis_balance_available)}` : '—'}
              </p>
            </div>
            <div className="bg-bg border border-border rounded-xl p-3.5">
              <p className="text-[11px] text-text-secondary">Delivery (CNC) Cash</p>
              <p className="text-base font-bold font-mono mt-1">
                {connected ? `₹${fmt(w.cnc_balance_available)}` : '—'}
              </p>
            </div>
            <div className="bg-bg border border-border rounded-xl p-3.5">
              <p className="text-[11px] text-text-secondary">Net Margin Used</p>
              <p className="text-base font-bold font-mono mt-1">
                {connected ? `₹${fmt(w.net_margin_used)}` : '—'}
              </p>
            </div>
            <div className="bg-bg border border-border rounded-xl p-3.5">
              <p className="text-[11px] text-text-secondary">Collateral</p>
              <p className="text-base font-bold font-mono mt-1">
                {connected ? `₹${fmt(w.collateral_available)}` : '—'}
              </p>
            </div>
          </div>

          {/* Live Holdings / Positions / Orders Tabs */}
          {connected && (
            <div className="space-y-3 pt-2">
              <div className="flex gap-2 border-b border-border pb-2.5">
                {[
                  { id: 'holdings', label: `Holdings (${holdings.length})`, icon: Briefcase },
                  { id: 'positions', label: `Positions (${positions.length})`, icon: TrendingUp },
                  { id: 'orders', label: `Orders (${orders.length})`, icon: ListOrdered },
                ].map((t) => (
                  <button
                    key={t.id}
                    onClick={() => setActiveTab(t.id)}
                    className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold transition ${
                      activeTab === t.id
                        ? 'bg-primary text-black'
                        : 'bg-bg border border-border text-text-secondary hover:text-text-primary'
                    }`}
                  >
                    <t.icon size={13} /> {t.label}
                  </button>
                ))}
              </div>

              {activeTab === 'holdings' && (
                <div className="space-y-2 max-h-64 overflow-y-auto">
                  {holdings.length === 0 ? (
                    <p className="text-xs text-text-secondary py-6 text-center">No Demat holdings in Groww.</p>
                  ) : (
                    holdings.map((h, i) => (
                      <div key={i} className="flex items-center justify-between gap-3 bg-bg border border-border rounded-xl px-4 py-2.5 text-xs">
                        <div>
                          <p className="font-bold text-text-primary">{h.trading_symbol}</p>
                          <p className="text-text-secondary font-mono">ISIN: {h.isin || '—'}</p>
                        </div>
                        <div className="flex items-center gap-3">
                          <div className="text-right font-mono">
                            <p className="font-bold">Qty: {h.quantity}</p>
                            <p className="text-text-secondary">Avg: ₹{fmt(h.average_price)}</p>
                          </div>
                          {Number(h.quantity) > 0 && (
                            <button
                              type="button"
                              disabled={syncing}
                              onClick={() => handleSellHoldingOrPos(h.trading_symbol, Number(h.quantity), 'CNC')}
                              className="px-2.5 py-1 rounded-lg bg-sell-dim text-sell border border-sell/30 font-bold hover:opacity-90 disabled:opacity-40"
                            >
                              Sell
                            </button>
                          )}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              )}

              {activeTab === 'positions' && (
                <div className="space-y-2 max-h-64 overflow-y-auto">
                  {positions.length === 0 ? (
                    <p className="text-xs text-text-secondary py-6 text-center">No active Groww positions.</p>
                  ) : (
                    positions.map((p, i) => (
                      <div key={i} className="flex items-center justify-between gap-3 bg-bg border border-border rounded-xl px-4 py-2.5 text-xs">
                        <div>
                          <p className="font-bold">{p.trading_symbol}</p>
                          <p className="text-text-secondary">{p.product} • {p.segment}</p>
                        </div>
                        <div className="flex items-center gap-3">
                          <div className="text-right font-mono">
                            <p className="font-bold">Net Qty: {p.quantity}</p>
                            <p className="text-text-secondary">Avg: ₹{fmt(p.net_price)}</p>
                          </div>
                          {Number(p.quantity) > 0 && (
                            <button
                              type="button"
                              disabled={syncing}
                              onClick={() => handleSellHoldingOrPos(p.trading_symbol, Number(p.quantity), p.product || 'MIS')}
                              className="px-2.5 py-1 rounded-lg bg-sell-dim text-sell border border-sell/30 font-bold hover:opacity-90 disabled:opacity-40"
                            >
                              Sell / Exit
                            </button>
                          )}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              )}

              {activeTab === 'orders' && (
                <div className="space-y-2 max-h-64 overflow-y-auto">
                  {orders.length === 0 ? (
                    <p className="text-xs text-text-secondary py-6 text-center">No Groww orders placed today.</p>
                  ) : (
                    orders.map((o, i) => (
                      <div key={i} className="flex items-center justify-between gap-3 bg-bg border border-border rounded-xl px-4 py-2.5 text-xs">
                        <div>
                          <p className="font-bold">
                            <span className={o.transaction_type === 'BUY' ? 'text-buy' : 'text-sell'}>{o.transaction_type}</span>{' '}
                            {o.trading_symbol} ({o.quantity})
                          </p>
                          <p className="text-text-secondary font-mono">{o.order_type} • {o.product} • {o.groww_order_id || '--'}</p>
                        </div>
                        <div className="flex items-center gap-2">
                          <span className="px-2 py-0.5 rounded bg-surface border border-border font-mono text-[10px]">
                            {o.order_status}
                          </span>
                          {['OPEN', 'PENDING', 'TRIGGER_PENDING', 'NEW'].includes((o.order_status || '').toUpperCase()) && o.groww_order_id && (
                            <button
                              type="button"
                              disabled={syncing}
                              onClick={() => handleCancelGrowwOrder(o.groww_order_id)}
                              className="px-2 py-0.5 rounded bg-sell-dim text-sell border border-sell/30 font-bold text-[10px] hover:opacity-90"
                            >
                              Cancel
                            </button>
                          )}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              )}
            </div>
          )}
        </motion.div>

        {/* GROWW CONNECTION PANEL */}
        <motion.div
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ delay: 0.05 }}
          className="bg-surface border border-border rounded-2xl p-6 space-y-5"
        >
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-xl bg-primary-dim text-primary flex items-center justify-center">
                <Link2 size={20} />
              </div>
              <div>
                <h2 className="text-base font-bold">Groww API Link</h2>
                <p className="text-xs text-text-secondary">
                  {connected ? `Token: ${walletData.token_masked}` : 'Connect your Groww account'}
                </p>
              </div>
            </div>
            <span
              className={`px-2.5 py-1 rounded-full text-[10px] font-bold border ${
                connected
                  ? 'bg-buy-dim text-buy border-buy/30'
                  : 'bg-sell-dim text-sell border-sell/30'
              }`}
            >
              {connected ? 'LIVE' : 'OFFLINE'}
            </span>
          </div>

          {connected ? (
            <div className="space-y-4">
              <div className="bg-bg border border-border rounded-xl p-3.5 text-xs space-y-1.5">
                <p className="text-text-secondary">Account Status</p>
                <p className="font-semibold text-buy">Authenticated &amp; Ready for Live Trading</p>
                {walletData?.synced_at && (
                  <p className="text-[11px] text-text-secondary">
                    Last synced: {new Date(walletData.synced_at).toLocaleString('en-IN')}
                  </p>
                )}
              </div>

              <button
                onClick={handleDisconnectGroww}
                className="w-full flex items-center justify-center gap-2 py-2.5 rounded-xl bg-sell-dim text-sell border border-sell/30 text-xs font-bold hover:opacity-90"
              >
                <Unlink size={14} /> Disconnect Groww Account
              </button>
            </div>
          ) : (
            <form onSubmit={handleConnectGroww} className="space-y-4">
              <div className="flex gap-2 p-1 bg-bg rounded-xl border border-border">
                <button
                  type="button"
                  onClick={() => setAuthMode('token')}
                  className={`flex-1 py-2 rounded-lg text-xs font-semibold transition ${
                    authMode === 'token' ? 'bg-primary text-black' : 'text-text-secondary'
                  }`}
                >
                  Access Token
                </button>
                <button
                  type="button"
                  onClick={() => setAuthMode('apikey')}
                  className={`flex-1 py-2 rounded-lg text-xs font-semibold transition ${
                    authMode === 'apikey' ? 'bg-primary text-black' : 'text-text-secondary'
                  }`}
                >
                  API Key + Secret
                </button>
              </div>

              {authMode === 'token' ? (
                <div>
                  <label className="text-xs text-text-secondary block mb-1.5">
                    Groww Access Token
                  </label>
                  <input
                    type="password"
                    required
                    value={accessToken}
                    onChange={(e) => setAccessToken(e.target.value)}
                    placeholder="Paste daily token from Groww"
                    className="w-full px-3.5 py-2.5 rounded-xl bg-bg border border-border text-sm focus:outline-none focus:border-primary"
                  />
                </div>
              ) : (
                <div className="space-y-3">
                  <div>
                    <label className="text-xs text-text-secondary block mb-1">API Key</label>
                    <input
                      type="text"
                      required
                      value={apiKey}
                      onChange={(e) => setApiKey(e.target.value)}
                      placeholder="Groww API Key"
                      className="w-full px-3.5 py-2 rounded-xl bg-bg border border-border text-sm focus:outline-none focus:border-primary"
                    />
                  </div>
                  <div>
                    <label className="text-xs text-text-secondary block mb-1">API Secret</label>
                    <input
                      type="password"
                      value={apiSecret}
                      onChange={(e) => setApiSecret(e.target.value)}
                      placeholder="Groww API Secret"
                      className="w-full px-3.5 py-2 rounded-xl bg-bg border border-border text-sm focus:outline-none focus:border-primary"
                    />
                  </div>
                  <div>
                    <label className="text-xs text-text-secondary block mb-1">TOTP Code (if using TOTP key)</label>
                    <input
                      type="text"
                      value={totp}
                      onChange={(e) => setTotp(e.target.value)}
                      placeholder="6-digit TOTP"
                      className="w-full px-3.5 py-2 rounded-xl bg-bg border border-border text-sm focus:outline-none focus:border-primary"
                    />
                  </div>
                </div>
              )}

              <button
                type="submit"
                disabled={connecting}
                className="w-full flex items-center justify-center gap-2 py-2.5 rounded-xl bg-primary text-black text-sm font-bold hover:opacity-90 disabled:opacity-50"
              >
                <KeyRound size={16} />
                {connecting ? 'Authenticating...' : 'Connect Groww Wallet'}
              </button>
              <p className="text-[11px] text-text-secondary">
                Tokens are encrypted with Fernet in MongoDB. Groww daily tokens expire at 6:00 AM IST.
              </p>
            </form>
          )}
        </motion.div>
      </div>

      {/* ADD FUNDS TO GROWW MODAL */}
      {showAddFundsGuide && (
        <div className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50 p-4">
          <div className="bg-surface border border-border rounded-2xl p-6 w-full max-w-md space-y-4">
            <div className="flex justify-between items-center">
              <h3 className="text-lg font-bold">Add Real Money to Groww Wallet</h3>
              <button onClick={() => setShowAddFundsGuide(false)} className="text-text-secondary hover:text-text-primary text-sm">
                Close
              </button>
            </div>
            <p className="text-xs text-text-secondary leading-relaxed">
              To comply with SEBI &amp; NPCI security rules, real bank transfers via <strong>UPI</strong> or <strong>NetBanking</strong> must be authorized directly inside Groww. Once added, your updated cash balance becomes immediately available for Autonomous Trading.
            </p>
            <div className="grid grid-cols-2 gap-3 text-xs">
              <div className="bg-bg border border-border rounded-xl p-3 flex items-center gap-2.5">
                <Smartphone size={18} className="text-primary" />
                <div>
                  <p className="font-bold">UPI (Instant)</p>
                  <p className="text-text-secondary text-[11px]">GPay, PhonePe, BHIM</p>
                </div>
              </div>
              <div className="bg-bg border border-border rounded-xl p-3 flex items-center gap-2.5">
                <Building2 size={18} className="text-primary" />
                <div>
                  <p className="font-bold">NetBanking / IMPS</p>
                  <p className="text-text-secondary text-[11px]">Linked Bank Account</p>
                </div>
              </div>
            </div>
            <div className="flex flex-col gap-2.5 pt-2">
              <a
                href="https://groww.in/user/balance"
                target="_blank"
                rel="noreferrer"
                className="w-full flex items-center justify-center gap-2 py-2.5 rounded-xl bg-primary text-black font-bold text-sm hover:opacity-90"
              >
                Open Groww Add Money Page <ExternalLink size={15} />
              </a>
              {connected && (
                <button
                  onClick={async () => {
                    await handleSyncGroww();
                    setShowAddFundsGuide(false);
                  }}
                  className="w-full py-2.5 rounded-xl bg-bg border border-border hover:bg-surface-hover font-semibold text-xs"
                >
                  I&apos;ve Added Funds — Sync Live Groww Balance Now
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
