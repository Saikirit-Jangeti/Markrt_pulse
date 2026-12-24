import { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { portfolioAPI, autoTraderAPI, paperAPI } from '../services/api';
import { SignalBadge } from '../components/SignalBadge';
import { TrendingUp, TrendingDown, Trash2, RefreshCw, Briefcase, Plus, PieChart as PieChartIcon, ArrowRight } from 'lucide-react';
import { PieChart, Pie, Cell, ResponsiveContainer, Tooltip as RechartsTooltip, Legend } from 'recharts';
import { motion } from 'framer-motion';

function PnlCell({ value, pct }) {
  const positive = value >= 0;
  return (
    <div className={`text-right flex flex-col items-end ${positive ? 'text-buy' : 'text-sell'}`}>
      <p className="font-mono font-bold text-sm">{positive ? '+' : ''}₹{Math.abs(value).toLocaleString('en-IN')}</p>
      <p className="font-mono text-xs font-semibold bg-bg/50 px-1.5 py-0.5 rounded mt-0.5">
        {positive ? '+' : ''}{pct?.toFixed(2)}%
      </p>
    </div>
  );
}

// Brand color palette for the pie chart
const PIE_COLORS = ['#00d09c', '#3b82f6', '#8b5cf6', '#f59e0b', '#ec4899', '#06b6d4', '#10b981', '#f43f5e'];

export default function Portfolio() {
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [livePositions, setLivePositions] = useState([]);
  const [paperPositions, setPaperPositions] = useState([]);
  const [loading, setLoading] = useState(true);
  const [removing, setRemoving] = useState('');

  const load = async () => {
    setLoading(true);
    try {
      const results = await Promise.allSettled([
        portfolioAPI.get(),
        autoTraderAPI.positions(),
        paperAPI.positions(),
      ]);
      if (results[0].status === 'fulfilled') setData(results[0].value.data);
      if (results[1].status === 'fulfilled') setLivePositions(results[1].value.data?.positions || []);
      if (results[2].status === 'fulfilled') setPaperPositions(results[2].value.data?.positions || []);
    } catch (err) {
      console.error(err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); }, []);

  const handleRemove = async (symbol) => {
    // Basic native confirmation for now
    if (!window.confirm(`Are you sure you want to remove ${symbol} from your portfolio?`)) return;
    setRemoving(symbol);
    try {
      await portfolioAPI.remove(symbol);
      await load(); // Reload data
    } catch (err) {
      console.error(err);
    } finally {
      setRemoving('');
    }
  };

  if (loading) {
    return (
      <div className="flex h-[80vh] items-center justify-center">
        <div className="w-10 h-10 rounded-full border-4 border-primary border-t-transparent animate-spin" />
      </div>
    );
  }

  const summary = data?.summary;
  const portfolio = data?.portfolio || [];

  // Prepare Pie Chart Data
  const pieData = portfolio.map(item => ({
    name: item.symbol,
    value: item.current_price * item.quantity
  })).sort((a, b) => b.value - a.value);

  const CustomPieTooltip = ({ active, payload }) => {
    if (active && payload && payload.length) {
      return (
        <div className="bg-surface border border-border p-3 rounded-xl shadow-xl z-50">
          <p className="font-bold text-sm mb-1">{payload[0].name}</p>
          <p className="font-mono text-text-secondary text-sm">
            ₹{payload[0].value.toLocaleString('en-IN', { maximumFractionDigits: 0 })}
          </p>
        </div>
      );
    }
    return null;
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      className="space-y-8 pb-10 max-w-7xl mx-auto"
    >
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold tracking-tight flex items-center gap-3">
            <Briefcase size={28} className="text-primary" /> My Portfolio
          </h1>
          <p className="text-text-secondary mt-1 text-sm">Track your holdings and analyze your asset allocation.</p>
        </div>
        <div className="flex gap-3">
          <button onClick={load} className="btn-secondary flex items-center justify-center gap-2">
            <RefreshCw size={16} /> <span className="hidden sm:inline">Refresh</span>
          </button>
          <button onClick={() => navigate('/explore')} className="btn-primary flex items-center justify-center gap-2 shadow-glow-primary">
            <Plus size={18} /> Add Investment
          </button>
        </div>
      </div>

      {portfolio.length === 0 ? (
        <motion.div
          initial={{ opacity: 0, scale: 0.95 }}
          animate={{ opacity: 1, scale: 1 }}
          className="bg-surface border border-border rounded-3xl text-center py-20 px-4 mt-8 flex flex-col items-center"
        >
          <div className="w-24 h-24 bg-bg rounded-full flex items-center justify-center mb-6 border border-border">
            <PieChartIcon size={40} className="text-text-secondary opacity-50" />
          </div>
          <h3 className="text-2xl font-bold mb-2">Your portfolio is empty</h3>
          <p className="text-text-secondary max-w-md mx-auto mb-8">
            Start building your wealth by exploring the market and adding simulated investments to track their performance.
          </p>
          <button onClick={() => navigate('/explore')} className="btn-primary flex items-center gap-2 text-lg px-8 py-4">
            Explore Markets <ArrowRight size={18} />
          </button>
        </motion.div>
      ) : (
        <>
          {/* Top Dashboard Row - Summary & Allocation */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">

            {/* Summary Cards */}
            {summary && (
              <div className="lg:col-span-2 grid grid-cols-2 lg:grid-cols-2 gap-4">
                <div className="bg-surface border border-border rounded-2xl p-6 flex flex-col justify-center">
                  <p className="text-text-secondary text-sm font-semibold uppercase tracking-wider mb-2">Invested Amount</p>
                  <p className="text-3xl lg:text-4xl font-mono font-bold">₹{summary.total_invested?.toLocaleString('en-IN')}</p>
                </div>

                <div className="bg-surface border border-border rounded-2xl p-6 flex flex-col justify-center relative overflow-hidden">
                  <div className="absolute top-0 right-0 w-32 h-32 bg-primary/5 rounded-full blur-3xl -mr-10 -mt-10" />
                  <p className="text-text-secondary text-sm font-semibold uppercase tracking-wider mb-2 relative z-10">Current Value</p>
                  <p className="text-3xl lg:text-4xl font-mono font-bold text-primary relative z-10">₹{summary.total_current_value?.toLocaleString('en-IN')}</p>
                </div>

                <div className={`bg-gradient-to-br from-surface to-bg border rounded-2xl p-6 flex flex-col justify-center relative overflow-hidden ${summary.total_pnl >= 0 ? 'border-buy/30' : 'border-sell/30'}`}>
                  <div className={`absolute bottom-0 right-0 w-40 h-40 rounded-full blur-3xl -mr-10 -mb-10 opacity-20 pointer-events-none ${summary.total_pnl >= 0 ? 'bg-buy' : 'bg-sell'}`} />
                  <p className="text-text-secondary text-sm font-semibold uppercase tracking-wider mb-2 relative z-10">Total Return</p>
                  <div className="relative z-10 flex items-baseline gap-3">
                    <p className={`text-3xl lg:text-4xl font-mono font-bold ${summary.total_pnl >= 0 ? 'text-buy' : 'text-sell'}`}>
                      {summary.total_pnl >= 0 ? '+' : ''}₹{summary.total_pnl?.toLocaleString('en-IN')}
                    </p>
                    <div className={`flex items-center gap-1 font-bold px-2.5 py-1 rounded-full text-sm ${summary.total_pnl_pct >= 0 ? 'bg-buy/10 text-buy' : 'bg-sell/10 text-sell'}`}>
                      {summary.total_pnl_pct >= 0 ? <TrendingUp size={14} /> : <TrendingDown size={14} />}
                      {Math.abs(summary.total_pnl_pct)?.toFixed(2)}%
                    </div>
                  </div>
                </div>

                <div className="bg-surface border border-border rounded-2xl p-6 flex flex-col justify-center">
                  <p className="text-text-secondary text-sm font-semibold uppercase tracking-wider mb-2">Total Holdings</p>
                  <p className="text-3xl lg:text-4xl font-mono font-bold">{portfolio.length} <span className="text-lg text-text-secondary font-sans font-medium">Assets</span></p>
                </div>
              </div>
            )}

            {/* Asset Allocation Pie Chart */}
            <div className="bg-surface border border-border rounded-2xl p-6 flex flex-col items-center justify-center min-h-[300px]">
              <h3 className="w-full text-left font-bold text-lg mb-2">Asset Allocation</h3>
              <div className="w-full relative flex-1 min-h-[220px]">
                <ResponsiveContainer width="100%" height="100%">
                  <PieChart>
                    <Pie
                      data={pieData}
                      cx="50%"
                      cy="50%"
                      innerRadius={60}
                      outerRadius={90}
                      paddingAngle={5}
                      dataKey="value"
                      stroke="none"
                    >
                      {pieData.map((entry, index) => (
                        <Cell key={`cell-${index}`} fill={PIE_COLORS[index % PIE_COLORS.length]} />
                      ))}
                    </Pie>
                    <RechartsTooltip content={<CustomPieTooltip />} />
                  </PieChart>
                </ResponsiveContainer>
              </div>
            </div>
          </div>

          {/* Holdings Table */}
          <div className="bg-surface border border-border rounded-2xl overflow-hidden mt-8 shadow-sm">
            <div className="p-6 border-b border-border bg-bg/50 flex items-center justify-between">
              <h2 className="text-xl font-bold">Your Holdings</h2>
              <span className="text-sm font-semibold text-text-secondary bg-surface border border-border px-3 py-1 rounded-full">
                {portfolio.length} Stocks
              </span>
            </div>

            <div className="overflow-x-auto hidden-scrollbar">
              <table className="w-full text-sm text-left whitespace-nowrap">
                <thead className="bg-bg/30 text-text-secondary text-xs uppercase font-bold tracking-wider">
                  <tr>
                    <th className="px-6 py-4">Asset</th>
                    <th className="px-6 py-4 text-right">Shares</th>
                    <th className="px-6 py-4 text-right">Avg. Price</th>
                    <th className="px-6 py-4 text-right">LTP</th>
                    <th className="px-6 py-4 text-right">Total P&L</th>
                    <th className="px-6 py-4 text-center">AI Signal</th>
                    <th className="px-6 py-4"></th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/50">
                  {portfolio.map(item => (
                    <tr key={item.symbol} className="hover:bg-card-hover transition-colors group">
                      <td className="px-6 py-4">
                        <button onClick={() => navigate(`/stock/${item.symbol}`)}
                          className="font-bold text-base hover:text-primary transition-colors flex flex-col items-start focus:outline-none">
                          <span className="font-mono tracking-tight">{item.symbol}</span>
                          <span className="text-text-secondary text-xs font-sans font-normal truncate max-w-[150px]">{item.name}</span>
                        </button>
                      </td>
                      <td className="px-6 py-4 text-right font-mono font-bold text-sm">
                        {item.quantity}
                      </td>
                      <td className="px-6 py-4 text-right font-mono text-text-secondary group-hover:text-text-primary transition-colors">
                        ₹{item.buy_price?.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                      </td>
                      <td className="px-6 py-4 text-right font-mono font-bold">
                        ₹{item.current_price?.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                      </td>
                      <td className="px-6 py-4">
                        <PnlCell value={item.pnl} pct={item.pnl_pct} />
                      </td>
                      <td className="px-6 py-4">
                        <div className="flex justify-center">
                          <SignalBadge signal={item.signal} size="sm" />
                        </div>
                      </td>
                      <td className="px-6 py-4 text-right">
                        <button
                          onClick={() => handleRemove(item.symbol)}
                          disabled={removing === item.symbol}
                          title="Remove from Portfolio"
                          className="p-2 rounded-lg hover:bg-sell/10 text-text-secondary hover:text-sell transition-colors disabled:opacity-50"
                        >
                          {removing === item.symbol ? (
                            <div className="w-4 h-4 rounded-full border-2 border-sell border-t-transparent animate-spin" />
                          ) : (
                            <Trash2 size={18} />
                          )}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}

      {/* Open Live & Paper Intraday/Delivery Positions with Protective SL & Target */}
      {(livePositions.length > 0 || paperPositions.length > 0) && (
        <div className="bg-surface border border-border rounded-2xl overflow-hidden shadow-sm">
          <div className="p-6 border-b border-border bg-bg/50 flex items-center justify-between">
            <h2 className="text-xl font-bold">Open Autonomous &amp; Intraday Positions</h2>
            <span className="text-xs font-semibold text-text-secondary">
              Live: {livePositions.length} | Paper: {paperPositions.length}
            </span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm text-left whitespace-nowrap">
              <thead className="bg-bg/30 text-text-secondary text-xs uppercase font-bold tracking-wider">
                <tr>
                  <th className="px-6 py-3">Symbol / Mode</th>
                  <th className="px-4 py-3 text-right">Qty</th>
                  <th className="px-4 py-3 text-right">Avg Entry</th>
                  <th className="px-4 py-3 text-right">LTP</th>
                  <th className="px-4 py-3 text-right">Stop-Loss</th>
                  <th className="px-4 py-3 text-right">Target</th>
                  <th className="px-4 py-3 text-right">Unrealised P&amp;L</th>
                  <th className="px-6 py-3 text-center">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/50 text-xs">
                {[
                  ...livePositions.map((p) => ({ ...p, _mode: 'LIVE' })),
                  ...paperPositions.map((p) => ({ ...p, _mode: 'PAPER' })),
                ].map((pos, idx) => {
                  const upnl = Number(pos.unrealized_pnl || 0);
                  return (
                    <tr key={pos.trade_id || pos.id || idx} className="hover:bg-card-hover/50">
                      <td className="px-6 py-3 font-bold">
                        <span className="text-white">{pos.symbol}</span>{' '}
                        <span className={`ml-1 px-1.5 py-0.5 rounded text-[10px] ${pos._mode === 'LIVE' ? 'bg-buy-dim text-buy' : 'bg-primary-dim text-primary'}`}>
                          {pos._mode}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-right font-mono">{pos.remaining_quantity ?? pos.quantity}</td>
                      <td className="px-4 py-3 text-right font-mono">₹{Number(pos.entry_price || 0).toFixed(2)}</td>
                      <td className="px-4 py-3 text-right font-mono">₹{Number(pos.current_price || pos.entry_price || 0).toFixed(2)}</td>
                      <td className="px-4 py-3 text-right font-mono text-sell">₹{Number(pos.stop_loss || 0).toFixed(2)}</td>
                      <td className="px-4 py-3 text-right font-mono text-buy">₹{Number(pos.target || 0).toFixed(2)}</td>
                      <td className={`px-4 py-3 text-right font-mono font-bold ${upnl >= 0 ? 'text-buy' : 'text-sell'}`}>
                        {upnl >= 0 ? '+' : ''}₹{upnl.toFixed(2)}
                      </td>
                      <td className="px-6 py-3 text-center text-gray-300">{pos.status || 'OPEN'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </motion.div>
  );
}
