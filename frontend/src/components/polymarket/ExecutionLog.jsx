import { useState, useEffect } from 'react';
import {
  getExecutionLog,
  getPositions,
  getPnlSummary,
  getCapitalUtilization,
} from '../../api/polymarket';
import { CheckCircle, XCircle, Clock, DollarSign, TrendingUp } from 'lucide-react';

export default function ExecutionLog({ showPositions = false }) {
  const [log, setLog] = useState([]);
  const [positions, setPositions] = useState([]);
  const [pnl, setPnl] = useState(null);
  const [capital, setCapital] = useState(null);
  const [tab, setTab] = useState(showPositions ? 'positions' : 'log');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    Promise.all([
      getExecutionLog(100).catch(() => ({ data: [] })),
      getPositions().catch(() => ({ data: [] })),
      getPnlSummary().catch(() => null),
      getCapitalUtilization().catch(() => null),
    ]).then(([l, p, pnlData, capData]) => {
      setLog(l.data || []);
      setPositions(p.data || []);
      setPnl(pnlData);
      setCapital(capData);
      setLoading(false);
    });
  }, []);

  if (loading) {
    return <div className="text-center py-12 text-gray-500">Loading...</div>;
  }

  return (
    <div className="space-y-6">
      {/* PnL summary cards */}
      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        <div className="bg-gray-900 rounded-lg border border-gray-800 p-4">
          <div className="flex items-center gap-2 text-xs text-gray-500 mb-1">
            <DollarSign className="w-3.5 h-3.5" />
            Realized PnL
          </div>
          <p
            className={`text-xl font-bold ${
              (pnl?.resolved?.realized_pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-red-400'
            }`}
          >
            ${pnl?.resolved?.realized_pnl?.toFixed(2) || '0.00'}
          </p>
        </div>
        <div className="bg-gray-900 rounded-lg border border-gray-800 p-4">
          <div className="flex items-center gap-2 text-xs text-gray-500 mb-1">
            <TrendingUp className="w-3.5 h-3.5" />
            ROI
          </div>
          <p className="text-xl font-bold text-white">
            {pnl?.resolved?.roi_pct?.toFixed(1) || '0.0'}%
          </p>
        </div>
        <div className="bg-gray-900 rounded-lg border border-gray-800 p-4">
          <div className="flex items-center gap-2 text-xs text-gray-500 mb-1">
            <Clock className="w-3.5 h-3.5" />
            Open Positions
          </div>
          <p className="text-xl font-bold text-white">{pnl?.open?.count || 0}</p>
          <p className="text-xs text-gray-500">
            ${pnl?.open?.capital_locked?.toFixed(0) || '0'} locked
          </p>
        </div>
        <div className="bg-gray-900 rounded-lg border border-gray-800 p-4">
          <div className="flex items-center gap-2 text-xs text-gray-500 mb-1">
            <DollarSign className="w-3.5 h-3.5" />
            Expected Profit
          </div>
          <p className="text-xl font-bold text-emerald-400">
            ${pnl?.open?.expected_profit?.toFixed(2) || '0.00'}
          </p>
        </div>
      </div>

      {/* Tabs */}
      <div className="flex gap-1 border-b border-gray-800">
        <button
          onClick={() => setTab('log')}
          className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
            tab === 'log'
              ? 'border-emerald-400 text-white'
              : 'border-transparent text-gray-500 hover:text-gray-300'
          }`}
        >
          Execution Log ({log.length})
        </button>
        <button
          onClick={() => setTab('positions')}
          className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
            tab === 'positions'
              ? 'border-emerald-400 text-white'
              : 'border-transparent text-gray-500 hover:text-gray-300'
          }`}
        >
          Positions ({positions.length})
        </button>
      </div>

      {/* Execution Log */}
      {tab === 'log' && (
        <div className="bg-gray-900 rounded-lg border border-gray-800 overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-gray-500 text-xs uppercase border-b border-gray-800">
                <th className="text-left px-4 py-2">Status</th>
                <th className="text-left px-4 py-2">Opportunity</th>
                <th className="text-left px-4 py-2">Mode</th>
                <th className="text-right px-4 py-2">Cost</th>
                <th className="text-right px-4 py-2">Legs</th>
                <th className="text-left px-4 py-2">Timestamp</th>
                <th className="text-left px-4 py-2">Errors</th>
              </tr>
            </thead>
            <tbody>
              {log.length > 0 ? (
                log.map((entry, i) => {
                  const errors =
                    typeof entry.errors === 'string'
                      ? JSON.parse(entry.errors || '[]')
                      : entry.errors || [];
                  return (
                    <tr key={i} className="border-t border-gray-800/50 hover:bg-gray-800/30">
                      <td className="px-4 py-2">
                        {entry.success ? (
                          <CheckCircle className="w-4 h-4 text-emerald-400" />
                        ) : (
                          <XCircle className="w-4 h-4 text-red-400" />
                        )}
                      </td>
                      <td className="px-4 py-2 font-mono text-xs text-gray-400 max-w-[200px] truncate">
                        {entry.opportunity_id}
                      </td>
                      <td className="px-4 py-2">
                        <span
                          className={`px-2 py-0.5 rounded text-xs ${
                            entry.dry_run
                              ? 'bg-blue-900/50 text-blue-400'
                              : 'bg-emerald-900/50 text-emerald-400'
                          }`}
                        >
                          {entry.dry_run ? 'PAPER' : 'LIVE'}
                        </span>
                      </td>
                      <td className="px-4 py-2 text-right font-mono text-gray-300">
                        ${entry.total_cost?.toFixed(2) || '0.00'}
                      </td>
                      <td className="px-4 py-2 text-right text-gray-400">
                        {(typeof entry.legs_filled === 'string'
                          ? JSON.parse(entry.legs_filled || '[]')
                          : entry.legs_filled || []
                        ).length}
                      </td>
                      <td className="px-4 py-2 text-gray-500 text-xs">
                        {entry.timestamp
                          ? new Date(entry.timestamp).toLocaleString()
                          : '—'}
                      </td>
                      <td className="px-4 py-2 text-red-400 text-xs max-w-[200px] truncate">
                        {errors.length > 0 ? errors[0] : '—'}
                      </td>
                    </tr>
                  );
                })
              ) : (
                <tr>
                  <td colSpan={7} className="px-4 py-8 text-center text-gray-600">
                    No executions yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      {/* Positions */}
      {tab === 'positions' && (
        <div className="bg-gray-900 rounded-lg border border-gray-800 overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-gray-500 text-xs uppercase border-b border-gray-800">
                <th className="text-left px-4 py-2">Status</th>
                <th className="text-left px-4 py-2">Strategy</th>
                <th className="text-right px-4 py-2">Entry Cost</th>
                <th className="text-right px-4 py-2">Expected Payout</th>
                <th className="text-right px-4 py-2">PnL</th>
                <th className="text-left px-4 py-2">Entry Time</th>
                <th className="text-left px-4 py-2">Resolution</th>
              </tr>
            </thead>
            <tbody>
              {positions.length > 0 ? (
                positions.map((pos, i) => (
                  <tr key={i} className="border-t border-gray-800/50 hover:bg-gray-800/30">
                    <td className="px-4 py-2">
                      <span
                        className={`px-2 py-0.5 rounded text-xs font-medium ${
                          pos.status === 'open'
                            ? 'bg-blue-900/50 text-blue-400'
                            : pos.status === 'resolved'
                            ? 'bg-emerald-900/50 text-emerald-400'
                            : 'bg-gray-800 text-gray-400'
                        }`}
                      >
                        {pos.status?.toUpperCase()}
                      </span>
                    </td>
                    <td className="px-4 py-2 text-gray-300">{pos.strategy}</td>
                    <td className="px-4 py-2 text-right font-mono text-gray-300">
                      ${pos.entry_cost?.toFixed(2)}
                    </td>
                    <td className="px-4 py-2 text-right font-mono text-gray-300">
                      ${pos.expected_payout?.toFixed(2)}
                    </td>
                    <td className="px-4 py-2 text-right font-mono">
                      {pos.realized_pnl != null ? (
                        <span
                          className={
                            pos.realized_pnl >= 0 ? 'text-emerald-400' : 'text-red-400'
                          }
                        >
                          ${pos.realized_pnl.toFixed(2)}
                        </span>
                      ) : (
                        <span className="text-gray-500">—</span>
                      )}
                    </td>
                    <td className="px-4 py-2 text-gray-500 text-xs">
                      {pos.entry_time
                        ? new Date(pos.entry_time).toLocaleString()
                        : '—'}
                    </td>
                    <td className="px-4 py-2 text-gray-500 text-xs">
                      {pos.resolution_time
                        ? new Date(pos.resolution_time).toLocaleString()
                        : '—'}
                    </td>
                  </tr>
                ))
              ) : (
                <tr>
                  <td colSpan={7} className="px-4 py-8 text-center text-gray-600">
                    No positions yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
