import { useState, useEffect, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Search,
  RefreshCw,
  Filter,
  ArrowUpDown,
} from 'lucide-react';
import { getOpportunities, getStrategies } from '../../api/polymarket';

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

function RoiBadge({ roi }) {
  const pct = (roi * 100).toFixed(1);
  let cls = 'bg-gray-800 text-gray-400';
  if (roi >= 0.5) cls = 'bg-emerald-900/50 text-emerald-400';
  else if (roi >= 0.2) cls = 'bg-yellow-900/50 text-yellow-400';
  return (
    <span className={`px-2 py-0.5 rounded text-xs font-mono font-bold ${cls}`}>
      {pct}%
    </span>
  );
}

export default function ArbScanner() {
  const navigate = useNavigate();
  const [opps, setOpps] = useState([]);
  const [strategies, setStrategies] = useState([]);
  const [loading, setLoading] = useState(false);
  const [filters, setFilters] = useState({
    strategy: '',
    minRoi: 0,
    limit: 50,
  });
  const [sortField, setSortField] = useState('annualized_roi');
  const [sortDir, setSortDir] = useState('desc');
  const [showFilters, setShowFilters] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const params = { limit: filters.limit };
      if (filters.strategy) params.strategy = filters.strategy;
      if (filters.minRoi > 0) params.min_roi = filters.minRoi;

      const [o, s] = await Promise.all([
        getOpportunities(params),
        getStrategies(),
      ]);
      setOpps(o.data || []);
      setStrategies(s || []);
    } catch (err) {
      console.error('Failed to load opportunities:', err);
    }
    setLoading(false);
  }, [filters]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const sorted = [...opps].sort((a, b) => {
    const va = a[sortField] ?? 0;
    const vb = b[sortField] ?? 0;
    return sortDir === 'desc' ? vb - va : va - vb;
  });

  const toggleSort = (field) => {
    if (sortField === field) {
      setSortDir((d) => (d === 'desc' ? 'asc' : 'desc'));
    } else {
      setSortField(field);
      setSortDir('desc');
    }
  };

  const SortHeader = ({ field, children }) => (
    <th
      className="px-4 py-2 text-left cursor-pointer hover:text-gray-300 select-none"
      onClick={() => toggleSort(field)}
    >
      <span className="flex items-center gap-1">
        {children}
        {sortField === field && (
          <ArrowUpDown className="w-3 h-3 text-emerald-400" />
        )}
      </span>
    </th>
  );

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-bold text-white">Arbitrage Scanner</h2>
          <p className="text-sm text-gray-500">
            {opps.length} opportunities detected across {strategies.length} strategies
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => setShowFilters(!showFilters)}
            className="px-3 py-1.5 rounded-md text-sm bg-gray-800 text-gray-300 hover:bg-gray-700 flex items-center gap-1.5"
          >
            <Filter className="w-4 h-4" />
            Filters
          </button>
          <button
            onClick={loadData}
            disabled={loading}
            className="px-3 py-1.5 rounded-md text-sm bg-emerald-600 text-white hover:bg-emerald-500 flex items-center gap-1.5 disabled:opacity-50"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>
        </div>
      </div>

      {/* Filters panel */}
      {showFilters && (
        <div className="bg-gray-900 rounded-lg border border-gray-800 p-4 grid grid-cols-1 md:grid-cols-3 gap-4">
          <div>
            <label className="block text-xs text-gray-500 mb-1">Strategy</label>
            <select
              value={filters.strategy}
              onChange={(e) => setFilters((f) => ({ ...f, strategy: e.target.value }))}
              className="w-full bg-gray-800 border border-gray-700 rounded-md px-3 py-1.5 text-sm text-gray-200"
            >
              <option value="">All Strategies</option>
              {Object.entries(STRATEGY_LABELS).map(([key, label]) => (
                <option key={key} value={key}>{label}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-xs text-gray-500 mb-1">Min Annualized ROI (%)</label>
            <input
              type="number"
              value={filters.minRoi}
              onChange={(e) => setFilters((f) => ({ ...f, minRoi: Number(e.target.value) }))}
              className="w-full bg-gray-800 border border-gray-700 rounded-md px-3 py-1.5 text-sm text-gray-200"
              min={0}
              step={5}
            />
          </div>
          <div>
            <label className="block text-xs text-gray-500 mb-1">Limit</label>
            <input
              type="number"
              value={filters.limit}
              onChange={(e) => setFilters((f) => ({ ...f, limit: Number(e.target.value) }))}
              className="w-full bg-gray-800 border border-gray-700 rounded-md px-3 py-1.5 text-sm text-gray-200"
              min={10}
              max={200}
              step={10}
            />
          </div>
        </div>
      )}

      {/* Opportunities table */}
      <div className="bg-gray-900 rounded-lg border border-gray-800 overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-gray-500 text-xs uppercase border-b border-gray-800">
              <th className="px-4 py-2 text-left">Strategy</th>
              <SortHeader field="description">Description</SortHeader>
              <SortHeader field="net_spread">Spread</SortHeader>
              <SortHeader field="annualized_roi">Ann. ROI</SortHeader>
              <SortHeader field="simple_roi">Simple ROI</SortHeader>
              <SortHeader field="days_to_resolution">Days</SortHeader>
              <SortHeader field="max_executable_size">Max Size</SortHeader>
              <SortHeader field="cost_to_enter">Cost</SortHeader>
            </tr>
          </thead>
          <tbody>
            {sorted.length > 0 ? (
              sorted.map((opp) => (
                <tr
                  key={opp.id}
                  className="border-t border-gray-800/50 hover:bg-gray-800/30 cursor-pointer"
                  onClick={() => navigate(`/scanner/${opp.id}`)}
                >
                  <td className="px-4 py-2.5">
                    <span
                      className="px-2 py-0.5 rounded text-xs font-medium whitespace-nowrap"
                      style={{
                        background: `${STRATEGY_COLORS[opp.strategy] || '#6b7280'}20`,
                        color: STRATEGY_COLORS[opp.strategy] || '#6b7280',
                      }}
                    >
                      {STRATEGY_LABELS[opp.strategy] || opp.strategy}
                    </span>
                  </td>
                  <td className="px-4 py-2.5 text-gray-300 max-w-sm truncate">
                    {opp.description || opp.id}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-emerald-400">
                    {(opp.net_spread * 100).toFixed(2)}%
                  </td>
                  <td className="px-4 py-2.5 text-right">
                    <RoiBadge roi={opp.annualized_roi} />
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-gray-400">
                    {(opp.simple_roi * 100).toFixed(2)}%
                  </td>
                  <td className="px-4 py-2.5 text-right text-gray-400">
                    {opp.days_to_resolution}d
                  </td>
                  <td className="px-4 py-2.5 text-right text-gray-400 font-mono">
                    ${opp.max_executable_size?.toFixed(0) || '—'}
                  </td>
                  <td className="px-4 py-2.5 text-right text-gray-400 font-mono">
                    ${opp.cost_to_enter?.toFixed(2) || '—'}
                  </td>
                </tr>
              ))
            ) : (
              <tr>
                <td colSpan={8} className="px-4 py-12 text-center text-gray-600">
                  {loading ? (
                    <RefreshCw className="w-6 h-6 animate-spin mx-auto" />
                  ) : (
                    'No opportunities found. Adjust filters or wait for the next scan.'
                  )}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
