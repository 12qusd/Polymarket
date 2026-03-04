import { useState, useEffect } from 'react';
import { Link } from 'react-router-dom';
import {
  BarChart,
  Bar,
  LineChart,
  Line,
  Area,
  AreaChart,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  PieChart,
  Pie,
  Cell,
  CartesianGrid,
  ReferenceLine,
} from 'recharts';
import {
  TrendingUp,
  DollarSign,
  Clock,
  Zap,
  ArrowUpRight,
  Activity,
  Settings,
  ChevronDown,
  ChevronUp,
  Check,
} from 'lucide-react';
import {
  getOpportunities,
  getStrategies,
  getPnlSummary,
  getCapitalUtilization,
  getMarketStats,
  getPerformance,
  getRiskParams,
  updateRiskParams,
} from '../../api/polymarket';

const STRATEGY_COLORS = {
  intra_market: '#10b981',
  cross_market: '#3b82f6',
  complementary: '#8b5cf6',
  multi_outcome: '#f59e0b',
  calendar: '#ef4444',
};

const STRATEGY_LABELS = {
  intra_market: '2A: Intra-Market',
  cross_market: '2B: Cross-Market',
  complementary: '2C: Complementary',
  multi_outcome: '2D: Multi-Outcome',
  calendar: '2E: Calendar',
};

function StatCard({ icon: Icon, label, value, sub, color = 'emerald' }) {
  const colors = {
    emerald: 'text-emerald-400 bg-emerald-400/10',
    blue: 'text-blue-400 bg-blue-400/10',
    yellow: 'text-yellow-400 bg-yellow-400/10',
    red: 'text-red-400 bg-red-400/10',
  };
  return (
    <div className="bg-gray-900 rounded-lg border border-gray-800 p-4">
      <div className="flex items-center gap-3">
        <div className={`p-2 rounded-lg ${colors[color]}`}>
          <Icon className="w-5 h-5" />
        </div>
        <div>
          <p className="text-xs text-gray-500 uppercase tracking-wider">{label}</p>
          <p className="text-xl font-bold text-white">{value}</p>
          {sub && <p className="text-xs text-gray-400">{sub}</p>}
        </div>
      </div>
    </div>
  );
}

function RoiIndicator({ roi }) {
  const pct = (roi * 100).toFixed(1);
  if (roi >= 0.5) return <span className="text-emerald-400 font-bold">{pct}%</span>;
  if (roi >= 0.2) return <span className="text-yellow-400 font-medium">{pct}%</span>;
  return <span className="text-gray-400">{pct}%</span>;
}

export default function Dashboard() {
  const [opps, setOpps] = useState([]);
  const [strategies, setStrategies] = useState([]);
  const [pnl, setPnl] = useState(null);
  const [capital, setCapital] = useState(null);
  const [marketStats, setMarketStats] = useState(null);
  const [performance, setPerformance] = useState(null);
  const [riskParams, setRiskParams] = useState({
    max_per_trade_pct: 2.0,
    min_confidence: 0.7,
    max_position_size: 100.0,
    max_total_exposure_pct: 100.0,
  });
  const [riskOpen, setRiskOpen] = useState(false);
  const [riskSaved, setRiskSaved] = useState(false);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    Promise.all([
      getOpportunities({ limit: 10 }).catch(() => ({ data: [] })),
      getStrategies().catch(() => []),
      getPnlSummary().catch(() => null),
      getCapitalUtilization().catch(() => null),
      getMarketStats().catch(() => null),
      getPerformance().catch(() => null),
      getRiskParams().catch(() => null),
    ]).then(([o, s, p, c, m, perf, rp]) => {
      setOpps(o.data || []);
      setStrategies(s);
      setPnl(p);
      setCapital(c);
      setMarketStats(m);
      setPerformance(perf);
      if (rp) setRiskParams(rp);
      setLoading(false);
    });
  }, []);

  const handleSaveRisk = async () => {
    try {
      const updated = await updateRiskParams(riskParams);
      setRiskParams(updated);
      setRiskSaved(true);
      setTimeout(() => setRiskSaved(false), 2000);
    } catch (e) {
      console.error('Failed to save risk params:', e);
    }
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center h-64">
        <Activity className="w-8 h-8 text-emerald-400 animate-spin" />
      </div>
    );
  }

  const totalActiveOpps = strategies.reduce((sum, s) => sum + s.active_count, 0);
  const bestRoi = strategies.length > 0 ? Math.max(...strategies.map((s) => s.max_annualized_roi)) : 0;

  return (
    <div className="space-y-6">
      {/* Stats row */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
        <StatCard
          icon={Zap}
          label="Active Opportunities"
          value={totalActiveOpps}
          sub={`across ${strategies.length} strategies`}
          color="emerald"
        />
        <StatCard
          icon={TrendingUp}
          label="Best Annualized ROI"
          value={`${bestRoi.toFixed(1)}%`}
          color="blue"
        />
        <StatCard
          icon={DollarSign}
          label="Realized PnL"
          value={pnl ? `$${pnl.resolved?.realized_pnl?.toFixed(2) || '0.00'}` : '$0.00'}
          sub={pnl ? `${pnl.resolved?.count || 0} resolved trades` : ''}
          color={pnl?.resolved?.realized_pnl >= 0 ? 'emerald' : 'red'}
        />
        <StatCard
          icon={Clock}
          label="Capital Locked"
          value={capital ? `$${capital.total_locked.toFixed(2)}` : '$0.00'}
          sub={capital ? `${capital.utilization_pct.toFixed(0)}% utilized` : ''}
          color="yellow"
        />
      </div>

      {/* Account Performance Chart */}
      {performance && performance.history && performance.history.length > 0 && (
        <div className="bg-gray-900 rounded-lg border border-gray-800 p-4">
          <h3 className="text-sm font-medium text-gray-400 mb-3">Account Performance</h3>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
            <div className="text-center">
              <p className="text-xs text-gray-500">Starting Balance</p>
              <p className="text-lg font-bold text-white">${performance.wallet.starting_balance.toFixed(2)}</p>
            </div>
            <div className="text-center">
              <p className="text-xs text-gray-500">Current Balance</p>
              <p className={`text-lg font-bold ${performance.wallet.current_balance >= performance.wallet.starting_balance ? 'text-emerald-400' : 'text-red-400'}`}>
                ${performance.wallet.current_balance.toFixed(2)}
              </p>
            </div>
            <div className="text-center">
              <p className="text-xs text-gray-500">Return</p>
              <p className={`text-lg font-bold ${performance.wallet.total_return_pct >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                {performance.wallet.total_return_pct >= 0 ? '+' : ''}{performance.wallet.total_return_pct.toFixed(2)}%
              </p>
            </div>
            <div className="text-center">
              <p className="text-xs text-gray-500">Total Trades</p>
              <p className="text-lg font-bold text-white">{performance.wallet.total_trades}</p>
            </div>
          </div>
          <ResponsiveContainer width="100%" height={280}>
            <AreaChart data={performance.history.map((s) => ({
              ...s,
              time: new Date(s.timestamp).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }),
            }))}>
              <defs>
                <linearGradient id="balanceGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="#10b981" stopOpacity={0.3} />
                  <stop offset="95%" stopColor="#10b981" stopOpacity={0} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
              <XAxis dataKey="time" tick={{ fill: '#6b7280', fontSize: 10 }} />
              <YAxis tick={{ fill: '#6b7280', fontSize: 11 }} domain={['auto', 'auto']} />
              <Tooltip
                contentStyle={{ background: '#1f2937', border: '1px solid #374151', borderRadius: '8px' }}
                labelStyle={{ color: '#e5e7eb' }}
                formatter={(value, name) => {
                  const labels = { balance: 'Balance', capital_locked: 'Locked', unrealized_pnl: 'Unrealized PnL' };
                  return [`$${Number(value).toFixed(2)}`, labels[name] || name];
                }}
              />
              <ReferenceLine y={performance.wallet.starting_balance} stroke="#6b7280" strokeDasharray="6 3" label={{ value: 'Start', fill: '#6b7280', fontSize: 10 }} />
              <Area type="monotone" dataKey="balance" stroke="#10b981" fill="url(#balanceGrad)" strokeWidth={2} />
              <Line type="monotone" dataKey="capital_locked" stroke="#6b7280" strokeDasharray="4 4" strokeWidth={1} dot={false} />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      )}

      {/* Risk Settings */}
      <div className="bg-gray-900 rounded-lg border border-gray-800">
        <button
          onClick={() => setRiskOpen(!riskOpen)}
          className="w-full px-4 py-3 flex items-center justify-between text-left"
        >
          <div className="flex items-center gap-2">
            <Settings className="w-4 h-4 text-gray-400" />
            <span className="text-sm font-medium text-gray-400">Risk Settings</span>
          </div>
          {riskOpen ? <ChevronUp className="w-4 h-4 text-gray-500" /> : <ChevronDown className="w-4 h-4 text-gray-500" />}
        </button>
        {riskOpen && (
          <div className="px-4 pb-4 border-t border-gray-800 pt-3">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
              <div>
                <label className="block text-xs text-gray-500 mb-1">Max Per Trade (%)</label>
                <input
                  type="number"
                  step="0.5"
                  value={riskParams.max_per_trade_pct}
                  onChange={(e) => setRiskParams({ ...riskParams, max_per_trade_pct: parseFloat(e.target.value) || 0 })}
                  className="w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-white focus:border-emerald-500 focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-xs text-gray-500 mb-1">Min Confidence</label>
                <input
                  type="number"
                  step="0.05"
                  min="0"
                  max="1"
                  value={riskParams.min_confidence}
                  onChange={(e) => setRiskParams({ ...riskParams, min_confidence: parseFloat(e.target.value) || 0 })}
                  className="w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-white focus:border-emerald-500 focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-xs text-gray-500 mb-1">Max Position Size ($)</label>
                <input
                  type="number"
                  step="10"
                  value={riskParams.max_position_size}
                  onChange={(e) => setRiskParams({ ...riskParams, max_position_size: parseFloat(e.target.value) || 0 })}
                  className="w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-white focus:border-emerald-500 focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-xs text-gray-500 mb-1">Max Total Exposure (%)</label>
                <input
                  type="number"
                  step="5"
                  value={riskParams.max_total_exposure_pct}
                  onChange={(e) => setRiskParams({ ...riskParams, max_total_exposure_pct: parseFloat(e.target.value) || 0 })}
                  className="w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-white focus:border-emerald-500 focus:outline-none"
                />
              </div>
            </div>
            <div className="mt-3 flex items-center gap-3">
              <button
                onClick={handleSaveRisk}
                className="px-4 py-1.5 bg-emerald-600 hover:bg-emerald-500 text-white text-sm rounded transition-colors"
              >
                Save
              </button>
              {riskSaved && (
                <span className="text-emerald-400 text-xs flex items-center gap-1">
                  <Check className="w-3 h-3" /> Saved
                </span>
              )}
            </div>
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Strategy breakdown chart */}
        <div className="bg-gray-900 rounded-lg border border-gray-800 p-4">
          <h3 className="text-sm font-medium text-gray-400 mb-4">Strategy Breakdown</h3>
          {strategies.length > 0 ? (
            <ResponsiveContainer width="100%" height={250}>
              <BarChart data={strategies.map((s) => ({
                name: STRATEGY_LABELS[s.strategy] || s.strategy,
                count: s.active_count,
                avgRoi: s.avg_annualized_roi,
                fill: STRATEGY_COLORS[s.strategy] || '#6b7280',
              }))}>
                <XAxis dataKey="name" tick={{ fill: '#9ca3af', fontSize: 11 }} angle={-20} />
                <YAxis tick={{ fill: '#9ca3af', fontSize: 11 }} />
                <Tooltip
                  contentStyle={{ background: '#1f2937', border: '1px solid #374151', borderRadius: '8px' }}
                  labelStyle={{ color: '#e5e7eb' }}
                />
                <Bar dataKey="count" name="Active Opps" radius={[4, 4, 0, 0]}>
                  {strategies.map((s, i) => (
                    <Cell key={i} fill={STRATEGY_COLORS[s.strategy] || '#6b7280'} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          ) : (
            <div className="h-[250px] flex items-center justify-center text-gray-600">
              No strategies active. Run a scan to detect opportunities.
            </div>
          )}
        </div>

        {/* Capital utilization */}
        <div className="bg-gray-900 rounded-lg border border-gray-800 p-4">
          <h3 className="text-sm font-medium text-gray-400 mb-4">Capital Utilization</h3>
          {capital ? (
            <div className="flex items-center justify-center h-[250px]">
              <div className="text-center">
                <ResponsiveContainer width={180} height={180}>
                  <PieChart>
                    <Pie
                      data={[
                        { name: 'Locked', value: capital.total_locked },
                        { name: 'Available', value: capital.available },
                      ]}
                      cx="50%"
                      cy="50%"
                      innerRadius={55}
                      outerRadius={80}
                      dataKey="value"
                    >
                      <Cell fill="#10b981" />
                      <Cell fill="#374151" />
                    </Pie>
                    <Tooltip />
                  </PieChart>
                </ResponsiveContainer>
                <p className="text-2xl font-bold text-white mt-2">
                  {capital.utilization_pct.toFixed(0)}%
                </p>
                <p className="text-xs text-gray-500">
                  ${capital.total_locked.toFixed(0)} / ${capital.max_exposure.toFixed(0)}
                </p>
              </div>
            </div>
          ) : (
            <div className="h-[250px] flex items-center justify-center text-gray-600">
              No position data available.
            </div>
          )}
        </div>
      </div>

      {/* Top opportunities table */}
      <div className="bg-gray-900 rounded-lg border border-gray-800">
        <div className="px-4 py-3 border-b border-gray-800 flex items-center justify-between">
          <h3 className="text-sm font-medium text-gray-400">Top Opportunities</h3>
          <Link
            to="/scanner"
            className="text-xs text-emerald-400 hover:text-emerald-300 flex items-center gap-1"
          >
            View all <ArrowUpRight className="w-3 h-3" />
          </Link>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-gray-500 text-xs uppercase">
                <th className="text-left px-4 py-2">Strategy</th>
                <th className="text-left px-4 py-2">Description</th>
                <th className="text-right px-4 py-2">Spread</th>
                <th className="text-right px-4 py-2">Ann. ROI</th>
                <th className="text-right px-4 py-2">Days</th>
                <th className="text-right px-4 py-2">Max Size</th>
              </tr>
            </thead>
            <tbody>
              {opps.length > 0 ? (
                opps.map((opp) => (
                  <tr key={opp.id} className="border-t border-gray-800/50 hover:bg-gray-800/30">
                    <td className="px-4 py-2">
                      <span
                        className="px-2 py-0.5 rounded text-xs font-medium"
                        style={{
                          background: `${STRATEGY_COLORS[opp.strategy] || '#6b7280'}20`,
                          color: STRATEGY_COLORS[opp.strategy] || '#6b7280',
                        }}
                      >
                        {opp.strategy}
                      </span>
                    </td>
                    <td className="px-4 py-2 text-gray-300 max-w-xs truncate">
                      <Link to={`/scanner/${opp.id}`} className="hover:text-white">
                        {opp.description || opp.id}
                      </Link>
                    </td>
                    <td className="px-4 py-2 text-right font-mono text-emerald-400">
                      {(opp.net_spread * 100).toFixed(2)}%
                    </td>
                    <td className="px-4 py-2 text-right font-mono">
                      <RoiIndicator roi={opp.annualized_roi} />
                    </td>
                    <td className="px-4 py-2 text-right text-gray-400">
                      {opp.days_to_resolution}d
                    </td>
                    <td className="px-4 py-2 text-right text-gray-400 font-mono">
                      ${opp.max_executable_size?.toFixed(0) || '—'}
                    </td>
                  </tr>
                ))
              ) : (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-gray-600">
                    No opportunities detected yet. The scanner will populate this automatically.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
