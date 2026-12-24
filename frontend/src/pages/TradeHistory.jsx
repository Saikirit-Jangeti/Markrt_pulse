import { useState, useEffect, useCallback } from 'react';
import { History, RefreshCw, TrendingUp, TrendingDown, Filter } from 'lucide-react';
import { autoTraderAPI, paperAPI } from '../services/api';

const fmtINR = (v) =>
  new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    maximumFractionDigits: 2,
  }).format(Number(v || 0));

export default function TradeHistory() {
  const [modeFilter, setModeFilter] = useState('ALL'); // ALL | LIVE | PAPER
  const [symbolFilter, setSymbolFilter] = useState('');
  const [liveTrades, setLiveTrades] = useState([]);
  const [paperTrades, setPaperTrades] = useState([]);
  const [loading, setLoading] = useState(true);

  const loadHistory = useCallback(async () => {
    setLoading(true);
    try {
      const [liveRes, paperRes] = await Promise.allSettled([
        autoTraderAPI.tradeHistory(),
        paperAPI.history(),
      ]);
      if (liveRes.status === 'fulfilled') {
        setLiveTrades((liveRes.value.data?.trades || []).map((t) => ({ ...t, _mode: 'LIVE' })));
      }
      if (paperRes.status === 'fulfilled') {
        setPaperTrades((paperRes.value.data?.history || []).map((t) => ({ ...t, _mode: 'PAPER' })));
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadHistory();
  }, [loadHistory]);

  const combined = [...liveTrades, ...paperTrades]
    .filter((t) => modeFilter === 'ALL' || t._mode === modeFilter)
    .filter((t) => !symbolFilter.trim() || (t.symbol || '').includes(symbolFilter.trim().toUpperCase()))
    .sort((a, b) => new Date(b.closed_at || b.opened_at || 0) - new Date(a.closed_at || a.opened_at || 0));

  const totalNetPnl = combined.reduce((acc, t) => acc + Number(t.realized_pnl ?? t.pnl ?? 0), 0);
  const wins = combined.filter((t) => Number(t.realized_pnl ?? t.pnl ?? 0) > 0).length;
  const winRate = combined.length ? ((wins / combined.length) * 100).toFixed(1) : '0.0';

  return (
    <div className="space-y-6 pb-10">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight flex items-center gap-2">
            <History className="text-primary" size={24} /> Trade Execution History
          </h1>
          <p className="text-xs text-text-secondary mt-1">
            Audit ledger of completed Live Groww trades and isolated Paper trades with entry/exit timestamps, strategies, and charges.
          </p>
        </div>
        <button
          onClick={loadHistory}
          className="px-4 py-2 rounded-xl bg-surface border border-border hover:bg-surface-hover text-xs font-semibold flex items-center gap-2 self-start"
        >
          <RefreshCw size={14} className={loading ? 'animate-spin' : ''} /> Refresh Ledger
        </button>
      </div>

      {/* Summary & Filters */}
      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        <div className="bg-surface border border-border rounded-xl p-4">
          <div className="text-[11px] text-text-secondary">Filtered Trades</div>
          <div className="text-xl font-mono font-bold text-white mt-1">{combined.length}</div>
        </div>
        <div className="bg-surface border border-border rounded-xl p-4">
          <div className="text-[11px] text-text-secondary">Win Rate</div>
          <div className="text-xl font-mono font-bold text-primary mt-1">{winRate}%</div>
        </div>
        <div className="bg-surface border border-border rounded-xl p-4">
          <div className="text-[11px] text-text-secondary">Total Realised P&L</div>
          <div className={`text-xl font-mono font-bold mt-1 ${totalNetPnl >= 0 ? 'text-buy' : 'text-sell'}`}>
            {fmtINR(totalNetPnl)}
          </div>
        </div>
        <div className="bg-surface border border-border rounded-xl p-4 flex flex-col justify-between gap-2">
          <div className="flex items-center gap-2 text-xs text-text-secondary">
            <Filter size={13} /> Filter Mode & Symbol
          </div>
          <div className="flex gap-2">
            <select
              value={modeFilter}
              onChange={(e) => setModeFilter(e.target.value)}
              className="bg-bg border border-border rounded-lg px-2 py-1 text-xs text-white"
            >
              <option value="ALL">All Modes</option>
              <option value="LIVE">Live Only</option>
              <option value="PAPER">Paper Only</option>
            </select>
            <input
              placeholder="Symbol..."
              value={symbolFilter}
              onChange={(e) => setSymbolFilter(e.target.value)}
              className="w-full bg-bg border border-border rounded-lg px-2 py-1 text-xs text-white uppercase"
            />
          </div>
        </div>
      </div>

      {/* Table */}
      <div className="bg-surface border border-border rounded-2xl overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-border bg-bg/40 text-text-secondary uppercase text-[11px]">
                <th className="py-3 px-4">Trade ID / Mode</th>
                <th className="py-3 px-3">Stock / Side</th>
                <th className="py-3 px-3 font-mono">Entry / Exit</th>
                <th className="py-3 px-3 font-mono">Qty</th>
                <th className="py-3 px-3">Strategy</th>
                <th className="py-3 px-3">Exit Reason</th>
                <th className="py-3 px-3 font-mono">Charges</th>
                <th className="py-3 px-3 font-mono">P&amp;L</th>
                <th className="py-3 px-4">Timestamps</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border/60">
              {combined.length === 0 ? (
                <tr>
                  <td colSpan={9} className="py-10 text-center text-text-secondary">
                    No closed trades match the current filter.
                  </td>
                </tr>
              ) : (
                combined.map((t, i) => {
                  const pnl = Number(t.realized_pnl ?? t.pnl ?? 0);
                  const pos = pnl >= 0;
                  return (
                    <tr key={t.trade_id || t.internal_trade_id || i} className="hover:bg-surface-hover/40 align-top">
                      <td className="py-3 px-4 font-mono">
                        <div className="text-white text-[11px]">{t.internal_trade_id || t.trade_id || t.id}</div>
                        <span
                          className={`inline-block mt-0.5 px-1.5 py-0.5 rounded text-[10px] font-bold ${
                            t._mode === 'LIVE' ? 'bg-buy-dim text-buy' : 'bg-primary-dim text-primary'
                          }`}
                        >
                          {t._mode}
                        </span>
                      </td>
                      <td className="py-3 px-3">
                        <div className="font-bold text-white">{t.symbol}</div>
                        <div className={`text-[10px] font-semibold ${t.side === 'BUY' ? 'text-buy' : 'text-sell'}`}>
                          {t.side || t.action} • {t.product || 'MIS'}
                        </div>
                      </td>
                      <td className="py-3 px-3 font-mono">
                        <div className="text-white">{fmtINR(t.entry_price)}</div>
                        <div className="text-text-secondary text-[11px]">Exit {fmtINR(t.exit_price)}</div>
                      </td>
                      <td className="py-3 px-3 font-mono text-white">{t.quantity}</td>
                      <td className="py-3 px-3">
                        <div className="text-gray-200">{t.strategy || '--'}</div>
                        {t.reasons?.length > 0 && (
                          <div className="text-[10px] text-text-secondary truncate max-w-[160px]">
                            {t.reasons[0]}
                          </div>
                        )}
                      </td>
                      <td className="py-3 px-3 text-gray-300">{t.close_reason || t.exit_reason || t.status}</td>
                      <td className="py-3 px-3 font-mono text-text-secondary">{fmtINR(t.charges_paid || 0)}</td>
                      <td className={`py-3 px-3 font-mono font-bold ${pos ? 'text-buy' : 'text-sell'}`}>
                        <span className="inline-flex items-center gap-1">
                          {pos ? <TrendingUp size={12} /> : <TrendingDown size={12} />}
                          {fmtINR(pnl)}
                        </span>
                      </td>
                      <td className="py-3 px-4 font-mono text-[10px] text-text-secondary whitespace-nowrap">
                        <div>In: {t.opened_at ? new Date(t.opened_at).toLocaleString() : '--'}</div>
                        <div>Out: {t.closed_at ? new Date(t.closed_at).toLocaleString() : '--'}</div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
