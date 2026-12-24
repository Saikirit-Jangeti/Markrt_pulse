import { useState, useEffect, useCallback } from 'react';
import { Link } from 'react-router-dom';
import {
  Settings as SettingsIcon,
  ShieldCheck,
  Server,
  Sliders,
  Bell,
  ListChecks,
  CheckCircle2,
  AlertTriangle,
  RefreshCw,
  ExternalLink,
} from 'lucide-react';
import {
  brokerAPI,
  autoTraderAPI,
  riskAPI,
  alertsAPI,
  healthAPI,
} from '../services/api';

export default function Settings() {
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState('');
  const [banner, setBanner] = useState(null);

  const [brokerStatus, setBrokerStatus] = useState(null);
  const [compliance, setCompliance] = useState({
    static_ip: '',
    static_ip_verified: false,
    algo_compliance_acknowledged: false,
  });
  const [health, setHealth] = useState(null);
  const [autoCfg, setAutoCfg] = useState(null);
  const [watchlistText, setWatchlistText] = useState('');
  const [riskCfg, setRiskCfg] = useState({});
  const [webhookUrl, setWebhookUrl] = useState('');

  const notify = (type, message) => {
    setBanner({ type, message });
    setTimeout(() => setBanner((b) => (b?.message === message ? null : b)), 5000);
  };

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const results = await Promise.allSettled([
        brokerAPI.status(),
        brokerAPI.compliance(),
        healthAPI.get(),
        autoTraderAPI.getConfig(),
        riskAPI.getConfig(),
      ]);
      const getVal = (i) => (results[i].status === 'fulfilled' ? results[i].value.data : null);

      setBrokerStatus(getVal(0));
      const comp = getVal(1);
      if (comp) {
        setCompliance((prev) => ({
          ...prev,
          static_ip_verified: Boolean(comp.static_ip_verified),
          algo_compliance_acknowledged: Boolean(comp.algo_compliance_acknowledged),
        }));
      }
      setHealth(getVal(2));
      const ac = getVal(3)?.config;
      if (ac) {
        setAutoCfg(ac);
        setWatchlistText((ac.watchlist || []).join(', '));
      }
      const rc = getVal(4)?.config;
      if (rc) setRiskCfg(rc);
    } catch (e) {
      notify('error', e?.response?.data?.detail || 'Failed to load settings');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleSaveCompliance = async (e) => {
    e.preventDefault();
    setSaving('compliance');
    try {
      await brokerAPI.updateCompliance(compliance);
      notify('success', 'Groww Static IP & Algo Compliance metadata saved.');
      await loadAll();
    } catch (err) {
      notify('error', err?.response?.data?.detail || 'Failed to save compliance metadata');
    } finally {
      setSaving('');
    }
  };

  const handleSavePreferences = async (e) => {
    e.preventDefault();
    setSaving('prefs');
    try {
      const watchlist = watchlistText
        .split(',')
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean);
      await autoTraderAPI.updateConfig({
        product_type: autoCfg?.product_type || 'BOTH',
        min_confidence: Number(autoCfg?.min_confidence || 70),
        enforce_market_hours: Boolean(autoCfg?.enforce_market_hours),
        watchlist,
      });
      notify('success', 'Trading preferences & watchlist updated.');
      await loadAll();
    } catch (err) {
      notify('error', err?.response?.data?.detail || 'Failed to update trading preferences');
    } finally {
      setSaving('');
    }
  };

  const handleSaveRisk = async (e) => {
    e.preventDefault();
    setSaving('risk');
    try {
      await riskAPI.updateConfig({
        max_risk_per_trade_inr: Number(riskCfg.max_risk_per_trade_inr),
        max_risk_per_trade_pct: Number(riskCfg.max_risk_per_trade_pct),
        max_daily_loss_inr: Number(riskCfg.max_daily_loss_inr),
        max_weekly_loss_inr: Number(riskCfg.max_weekly_loss_inr),
        max_open_positions: Number(riskCfg.max_open_positions),
        max_trades_per_day: Number(riskCfg.max_trades_per_day),
        max_total_capital_deployed_inr: Number(riskCfg.max_total_capital_deployed_inr),
        min_risk_reward: Number(riskCfg.min_risk_reward),
        max_consecutive_losses: Number(riskCfg.max_consecutive_losses),
      });
      notify('success', 'Risk settings updated.');
      await loadAll();
    } catch (err) {
      notify('error', err?.response?.data?.detail || 'Failed to update risk limits');
    } finally {
      setSaving('');
    }
  };

  const handleSaveAlerts = async (e) => {
    e.preventDefault();
    setSaving('alerts');
    try {
      await alertsAPI.config({ webhook_url: webhookUrl.trim() || null });
      notify('success', 'Notification channel preferences saved.');
    } catch (err) {
      notify('error', err?.response?.data?.detail || 'Failed to save notification settings');
    } finally {
      setSaving('');
    }
  };

  if (loading && !health) {
    return <div className="p-8 text-center text-text-secondary">Loading Settings...</div>;
  }

  const groww = brokerStatus?.groww || {};

  return (
    <div className="space-y-6 pb-10">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight flex items-center gap-2">
            <SettingsIcon className="text-primary" size={24} /> Platform Settings & Compliance
          </h1>
          <p className="text-xs text-text-secondary mt-1">
            Configure Groww Static IP verification, trading preferences, risk parameters, watchlists, notifications, and system health. Secrets are never displayed.
          </p>
        </div>
        <button
          onClick={loadAll}
          className="px-4 py-2 rounded-xl bg-surface border border-border hover:bg-surface-hover text-xs font-semibold flex items-center gap-2 self-start"
        >
          <RefreshCw size={14} /> Refresh Status
        </button>
      </div>

      {banner && (
        <div
          className={`p-3.5 rounded-xl border text-xs font-medium flex items-center gap-2 ${
            banner.type === 'error'
              ? 'bg-sell-dim border-sell/40 text-sell'
              : 'bg-buy-dim border-buy/40 text-buy'
          }`}
        >
          {banner.type === 'error' ? <AlertTriangle size={16} /> : <CheckCircle2 size={16} />}
          {banner.message}
        </div>
      )}

      {/* System & Broker Health Cards */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="bg-surface border border-border rounded-2xl p-5 space-y-2">
          <div className="flex items-center justify-between text-xs text-text-secondary">
            <span className="flex items-center gap-1.5"><Server size={15} className="text-primary" /> Backend & DB Health</span>
            <span className={`font-bold ${health?.status === 'healthy' ? 'text-buy' : 'text-hold'}`}>
              {(health?.status || 'unknown').toUpperCase()}
            </span>
          </div>
          <div className="text-sm font-mono text-white">MongoDB: {health?.database || '--'}</div>
          <div className="text-[11px] text-text-secondary">Checked: {health?.timestamp ? new Date(health.timestamp).toLocaleTimeString() : '--'}</div>
        </div>

        <div className="bg-surface border border-border rounded-2xl p-5 space-y-2">
          <div className="flex items-center justify-between text-xs text-text-secondary">
            <span>Groww Broker Connection</span>
            <span className={`font-bold ${groww.connected && !groww.token_expired ? 'text-buy' : 'text-sell'}`}>
              {groww.connected ? (groww.token_expired ? 'TOKEN EXPIRED' : 'CONNECTED') : 'DISCONNECTED'}
            </span>
          </div>
          <div className="text-sm font-mono text-white">Masked Token: {groww.token_masked || 'Not configured'}</div>
          <Link to="/wallet" className="text-xs text-primary hover:underline inline-flex items-center gap-1">
            Manage API Key / Token in Wallet <ExternalLink size={12} />
          </Link>
        </div>

        <div className="bg-surface border border-border rounded-2xl p-5 space-y-2">
          <div className="flex items-center justify-between text-xs text-text-secondary">
            <span>Reconciliation & Static IP</span>
            <span className={`font-bold ${groww.reconciliation_blocked ? 'text-sell' : 'text-buy'}`}>
              {groww.reconciliation_blocked ? 'BLOCKED' : 'CLEAR'}
            </span>
          </div>
          <div className="text-sm font-mono text-white">
            Static IP: {compliance.static_ip_verified ? 'Verified' : 'Pending'}
          </div>
          <div className="text-[11px] text-text-secondary">
            Compliance Ack: {compliance.algo_compliance_acknowledged ? 'Confirmed' : 'Pending'}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Groww Static IP & Regulatory Compliance */}
        <form onSubmit={handleSaveCompliance} className="bg-surface border border-border rounded-2xl p-6 space-y-4">
          <h2 className="text-base font-bold flex items-center gap-2">
            <ShieldCheck size={18} className="text-primary" /> Groww Static IP & SEBI Compliance
          </h2>
          <p className="text-xs text-text-secondary">
            Groww Trading API requires API orders to originate from an explicitly whitelisted Static IPv4 address.
          </p>
          <div>
            <label className="text-xs text-text-secondary block mb-1">Whitelisted Static IPv4 (stored masked in status)</label>
            <input
              type="text"
              placeholder="e.g. 203.0.113.10"
              value={compliance.static_ip}
              onChange={(e) => setCompliance({ ...compliance, static_ip: e.target.value })}
              className="w-full bg-bg border border-border rounded-xl px-3 py-2 text-sm font-mono text-white"
            />
          </div>
          <label className="flex items-center gap-2.5 text-xs text-gray-300 cursor-pointer">
            <input
              type="checkbox"
              checked={compliance.static_ip_verified}
              onChange={(e) => setCompliance({ ...compliance, static_ip_verified: e.target.checked })}
              className="accent-primary"
            />
            My backend outbound IP / GROWW_PROXY_URL is whitelisted in the Groww Developer Dashboard.
          </label>
          <label className="flex items-center gap-2.5 text-xs text-gray-300 cursor-pointer">
            <input
              type="checkbox"
              checked={compliance.algo_compliance_acknowledged}
              onChange={(e) => setCompliance({ ...compliance, algo_compliance_acknowledged: e.target.checked })}
              className="accent-primary"
            />
            I have verified Groww API permissions and applicable SEBI / NSE / BSE retail algo rules.
          </label>
          <button
            type="submit"
            disabled={saving === 'compliance'}
            className="px-4 py-2 rounded-xl bg-primary text-black text-xs font-bold hover:opacity-90"
          >
            {saving === 'compliance' ? 'Saving...' : 'Save Compliance Verification'}
          </button>
        </form>

        {/* Trading Preferences & Watchlist */}
        <form onSubmit={handleSavePreferences} className="bg-surface border border-border rounded-2xl p-6 space-y-4">
          <h2 className="text-base font-bold flex items-center gap-2">
            <ListChecks size={18} className="text-primary" /> Trading Preferences & Watchlist
          </h2>
          <div className="grid grid-cols-2 gap-3 text-xs">
            <div>
              <label className="text-text-secondary block mb-1">Default Product Type</label>
              <select
                value={autoCfg?.product_type || 'BOTH'}
                onChange={(e) => setAutoCfg({ ...autoCfg, product_type: e.target.value })}
                className="w-full bg-bg border border-border rounded-xl px-3 py-2 text-white"
              >
                <option value="BOTH">BOTH (MIS + CNC)</option>
                <option value="MIS">MIS (Intraday)</option>
                <option value="CNC">CNC (Delivery)</option>
              </select>
            </div>
            <div>
              <label className="text-text-secondary block mb-1">Min Confidence (%)</label>
              <input
                type="number"
                min="50"
                max="95"
                value={autoCfg?.min_confidence ?? 70}
                onChange={(e) => setAutoCfg({ ...autoCfg, min_confidence: Number(e.target.value) })}
                className="w-full bg-bg border border-border rounded-xl px-3 py-2 font-mono text-white"
              />
            </div>
          </div>
          <div>
            <label className="text-xs text-text-secondary block mb-1">Trading Watchlist (comma-separated NSE symbols)</label>
            <textarea
              rows={2}
              value={watchlistText}
              onChange={(e) => setWatchlistText(e.target.value)}
              className="w-full bg-bg border border-border rounded-xl px-3 py-2 text-xs font-mono text-white"
            />
          </div>
          <label className="flex items-center gap-2.5 text-xs text-gray-300 cursor-pointer">
            <input
              type="checkbox"
              checked={Boolean(autoCfg?.enforce_market_hours)}
              onChange={(e) => setAutoCfg({ ...autoCfg, enforce_market_hours: e.target.checked })}
              className="accent-primary"
            />
            Enforce NSE market session hours (09:15 - 15:30 IST) for automated execution
          </label>
          <button
            type="submit"
            disabled={saving === 'prefs'}
            className="px-4 py-2 rounded-xl bg-primary text-black text-xs font-bold hover:opacity-90"
          >
            {saving === 'prefs' ? 'Saving...' : 'Save Preferences'}
          </button>
        </form>

        {/* Risk Parameters */}
        <form onSubmit={handleSaveRisk} className="bg-surface border border-border rounded-2xl p-6 space-y-4">
          <h2 className="text-base font-bold flex items-center gap-2">
            <Sliders size={18} className="text-primary" /> Core Risk Limits
          </h2>
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 text-xs">
            {[
              ['max_risk_per_trade_inr', 'Max Risk / Trade (INR)'],
              ['max_risk_per_trade_pct', 'Max Risk / Trade (%)'],
              ['max_daily_loss_inr', 'Max Daily Loss (INR)'],
              ['max_weekly_loss_inr', 'Max Weekly Loss (INR)'],
              ['max_open_positions', 'Max Open Positions'],
              ['max_trades_per_day', 'Max Trades / Day'],
              ['max_total_capital_deployed_inr', 'Max Deployed (INR)'],
              ['min_risk_reward', 'Min R:R Ratio'],
              ['max_consecutive_losses', 'Max Consec Losses'],
            ].map(([key, label]) => (
              <div key={key}>
                <label className="text-[11px] text-text-secondary block mb-1">{label}</label>
                <input
                  type="number"
                  step="any"
                  value={riskCfg[key] ?? ''}
                  onChange={(e) => setRiskCfg({ ...riskCfg, [key]: e.target.value })}
                  className="w-full bg-bg border border-border rounded-lg px-2.5 py-1.5 font-mono text-white"
                />
              </div>
            ))}
          </div>
          <button
            type="submit"
            disabled={saving === 'risk'}
            className="px-4 py-2 rounded-xl bg-primary text-black text-xs font-bold hover:opacity-90"
          >
            {saving === 'risk' ? 'Saving...' : 'Save Risk Settings'}
          </button>
        </form>

        {/* Notifications Config */}
        <form onSubmit={handleSaveAlerts} className="bg-surface border border-border rounded-2xl p-6 space-y-4">
          <h2 className="text-base font-bold flex items-center gap-2">
            <Bell size={18} className="text-primary" /> Notification Channel Settings
          </h2>
          <p className="text-xs text-text-secondary">
            Optionally configure an external webhook (Slack/Discord/custom HTTPS endpoint) to receive trade, stop-loss, and kill-switch alerts.
          </p>
          <div>
            <label className="text-xs text-text-secondary block mb-1">Webhook URL (optional)</label>
            <input
              type="url"
              placeholder="https://hooks.example.com/..."
              value={webhookUrl}
              onChange={(e) => setWebhookUrl(e.target.value)}
              className="w-full bg-bg border border-border rounded-xl px-3 py-2 text-xs font-mono text-white"
            />
          </div>
          <button
            type="submit"
            disabled={saving === 'alerts'}
            className="px-4 py-2 rounded-xl bg-surface-hover border border-border text-white text-xs font-bold hover:bg-border"
          >
            {saving === 'alerts' ? 'Saving...' : 'Update Alert Channel'}
          </button>
        </form>
      </div>
    </div>
  );
}
