import { useState, useEffect } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import {
  ArrowLeft,
  Play,
  AlertTriangle,
  Brain,
  RefreshCw,
  ShieldCheck,
  ShieldX,
  Clock,
  TrendingUp,
  BarChart3,
} from 'lucide-react';
import {
  getOpportunity,
  getMarket,
  executeOpportunity,
  analyzeOpportunity,
  getAnalysis,
} from '../../api/polymarket';

const STRATEGY_LABELS = {
  intra_market: '2A: Intra-Market Overround',
  cross_market: '2B: Cross-Market Direct',
  complementary: '2C: Complementary Event',
  multi_outcome: '2D: Multi-Outcome Completeness',
  calendar: '2E: Calendar / Time-Decay',
};

export default function OpportunityDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const [opp, setOpp] = useState(null);
  const [loading, setLoading] = useState(true);
  const [executing, setExecuting] = useState(false);
  const [execResult, setExecResult] = useState(null);
  const [sizeInput, setSizeInput] = useState('');

  // Underlying markets
  const [markets, setMarkets] = useState({});
  const [marketsLoading, setMarketsLoading] = useState(false);

  // AI Analysis
  const [analysis, setAnalysis] = useState(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [analysisLoaded, setAnalysisLoaded] = useState(false);

  useEffect(() => {
    getOpportunity(id)
      .then((data) => {
        setOpp(data);
        setLoading(false);
      })
      .catch(() => setLoading(false));

    // Load existing analysis
    getAnalysis(id)
      .then((data) => {
        if (data.exists) {
          setAnalysis(data);
        }
        setAnalysisLoaded(true);
      })
      .catch(() => setAnalysisLoaded(true));
  }, [id]);

  // Fetch underlying markets once opportunity is loaded
  useEffect(() => {
    if (!opp) return;
    const legs = typeof opp.legs === 'string' ? JSON.parse(opp.legs) : opp.legs || [];
    const marketIds = [...new Set(legs.map((l) => l.market_id).filter(Boolean))];
    if (marketIds.length === 0) return;

    setMarketsLoading(true);
    Promise.all(marketIds.map((mid) => getMarket(mid).catch(() => null)))
      .then((results) => {
        const map = {};
        results.forEach((m) => {
          if (m && m.market_id) map[m.market_id] = m;
        });
        setMarkets(map);
        setMarketsLoading(false);
      })
      .catch(() => setMarketsLoading(false));
  }, [opp]);

  const handleExecute = async () => {
    setExecuting(true);
    try {
      const result = await executeOpportunity({
        opportunity_id: id,
        size_usdc: sizeInput ? Number(sizeInput) : undefined,
      });
      setExecResult(result);
    } catch (err) {
      setExecResult({ success: false, error: err.message });
    }
    setExecuting(false);
  };

  const handleAnalyze = async () => {
    setAnalyzing(true);
    try {
      const result = await analyzeOpportunity(id);
      setAnalysis(result);
    } catch (err) {
      setAnalysis({
        recommendation: 'ERROR',
        analysis_text: `Analysis failed: ${err.message}`,
        confidence_score: 0,
        risk_factors: [],
      });
    }
    setAnalyzing(false);
  };

  if (loading) {
    return <div className="text-center py-12 text-gray-500">Loading...</div>;
  }

  if (!opp || opp.error) {
    return (
      <div className="text-center py-12">
        <p className="text-gray-500 mb-4">Opportunity not found</p>
        <button
          onClick={() => navigate('/scanner')}
          className="text-emerald-400 hover:text-emerald-300"
        >
          Back to Scanner
        </button>
      </div>
    );
  }

  const legs = typeof opp.legs === 'string' ? JSON.parse(opp.legs) : opp.legs || [];
  const metadata = typeof opp.metadata === 'string' ? JSON.parse(opp.metadata) : opp.metadata || {};

  return (
    <div className="space-y-6 max-w-4xl">
      {/* Back button */}
      <button
        onClick={() => navigate('/scanner')}
        className="flex items-center gap-1.5 text-sm text-gray-400 hover:text-gray-200"
      >
        <ArrowLeft className="w-4 h-4" /> Back to Scanner
      </button>

      {/* Header */}
      <div className="bg-gray-900 rounded-lg border border-gray-800 p-6">
        <div className="flex items-start justify-between">
          <div>
            <span className="text-xs font-medium text-emerald-400 uppercase tracking-wider">
              {STRATEGY_LABELS[opp.strategy] || opp.strategy}
            </span>
            <h2 className="text-xl font-bold text-white mt-1">
              {opp.description || opp.id}
            </h2>
            <p className="text-sm text-gray-500 mt-1 font-mono">{opp.id}</p>
          </div>
          <div className="text-right">
            <p className="text-3xl font-bold text-emerald-400">
              {(opp.annualized_roi * 100).toFixed(1)}%
            </p>
            <p className="text-xs text-gray-500">Annualized ROI</p>
          </div>
        </div>
      </div>

      {/* Metrics grid */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        {[
          { label: 'Cost to Enter', value: `$${opp.cost_to_enter?.toFixed(4)}` },
          { label: 'Guaranteed Payout', value: `$${opp.guaranteed_payout?.toFixed(4)}` },
          { label: 'Gross Spread', value: `${(opp.gross_spread * 100).toFixed(3)}%` },
          { label: 'Fees', value: `$${opp.fees?.toFixed(4)}` },
          { label: 'Net Spread', value: `${(opp.net_spread * 100).toFixed(3)}%` },
          { label: 'Simple ROI', value: `${(opp.simple_roi * 100).toFixed(2)}%` },
          { label: 'Days to Resolution', value: `${opp.days_to_resolution}d` },
          { label: 'Max Executable Size', value: `$${opp.max_executable_size?.toFixed(0)}` },
        ].map(({ label, value }) => (
          <div key={label} className="bg-gray-900 rounded-lg border border-gray-800 p-3">
            <p className="text-xs text-gray-500">{label}</p>
            <p className="text-lg font-mono text-white mt-0.5">{value}</p>
          </div>
        ))}
      </div>

      {/* Legs */}
      {legs.length > 0 && (
        <div className="bg-gray-900 rounded-lg border border-gray-800">
          <div className="px-4 py-3 border-b border-gray-800">
            <h3 className="text-sm font-medium text-gray-400">Trade Legs</h3>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-gray-500 text-xs uppercase">
                  <th className="text-left px-4 py-2">#</th>
                  <th className="text-left px-4 py-2">Market</th>
                  <th className="text-left px-4 py-2">Outcome</th>
                  <th className="text-left px-4 py-2">Side</th>
                  <th className="text-right px-4 py-2">Price</th>
                  <th className="text-right px-4 py-2">Size</th>
                </tr>
              </thead>
              <tbody>
                {legs.map((leg, i) => {
                  const market = markets[leg.market_id];
                  const marketLabel = market
                    ? `${market.question?.slice(0, 60)}${market.question?.length > 60 ? '...' : ''}`
                    : leg.market_id || leg.token_id || '—';
                  return (
                    <tr key={i} className="border-t border-gray-800/50">
                      <td className="px-4 py-2 text-gray-500">{i + 1}</td>
                      <td className="px-4 py-2 text-gray-300 max-w-xs">
                        <div className="truncate" title={market?.question || leg.market_id}>
                          {marketLabel}
                        </div>
                        {market && (
                          <div className="text-[10px] text-gray-600 font-mono truncate">
                            {leg.market_id}
                          </div>
                        )}
                      </td>
                      <td className="px-4 py-2 text-gray-300">
                        {leg.outcome_label || leg.label || '—'}
                      </td>
                      <td className="px-4 py-2">
                        <span
                          className={`px-2 py-0.5 rounded text-xs font-medium ${
                            leg.side === 'BUY'
                              ? 'bg-emerald-900/50 text-emerald-400'
                              : 'bg-red-900/50 text-red-400'
                          }`}
                        >
                          {leg.side}
                        </span>
                      </td>
                      <td className="px-4 py-2 text-right font-mono text-gray-200">
                        ${leg.target_price?.toFixed(4) || leg.price?.toFixed(4) || '—'}
                      </td>
                      <td className="px-4 py-2 text-right font-mono text-gray-400">
                        {leg.size?.toFixed(2) || '—'}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Underlying Markets */}
      {Object.keys(markets).length > 0 && (
        <div className="bg-gray-900 rounded-lg border border-gray-800">
          <div className="px-4 py-3 border-b border-gray-800">
            <h3 className="text-sm font-medium text-gray-400 flex items-center gap-2">
              <BarChart3 className="w-4 h-4" />
              Underlying Markets
            </h3>
          </div>
          <div className="p-4 space-y-4">
            {Object.values(markets).map((m) => {
              const outcomes = typeof m.outcomes_json === 'string'
                ? JSON.parse(m.outcomes_json || '[]')
                : m.outcomes_json || [];
              return (
                <div
                  key={m.market_id}
                  className="bg-gray-800/50 rounded-lg p-4 border border-gray-700/50"
                >
                  <div className="flex items-start justify-between mb-3">
                    <div>
                      <h4 className="text-sm font-medium text-white">{m.question}</h4>
                      <div className="flex items-center gap-3 mt-1 text-xs text-gray-500">
                        {m.category && <span>{m.category}</span>}
                        {m.end_date && (
                          <span className="flex items-center gap-1">
                            <Clock className="w-3 h-3" />
                            {new Date(m.end_date).toLocaleDateString()}
                          </span>
                        )}
                        {m.resolution_source && <span>Source: {m.resolution_source}</span>}
                      </div>
                    </div>
                  </div>

                  {/* Outcomes */}
                  {outcomes.length > 0 && (
                    <div className="grid grid-cols-2 md:grid-cols-3 gap-2 mb-3">
                      {outcomes.map((o, idx) => (
                        <div key={idx} className="bg-gray-900/50 rounded px-3 py-2">
                          <p className="text-xs text-gray-400">{o.label || o.outcome || `Outcome ${idx + 1}`}</p>
                          <div className="flex items-center gap-2 mt-1">
                            <span className="text-xs text-emerald-400 font-mono">
                              Bid: ${(o.best_bid ?? o.bid ?? 0).toFixed(3)}
                            </span>
                            <span className="text-xs text-red-400 font-mono">
                              Ask: ${(o.best_ask ?? o.ask ?? 0).toFixed(3)}
                            </span>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  {/* Market stats */}
                  <div className="flex items-center gap-4 text-xs text-gray-500">
                    <span className="flex items-center gap-1">
                      <TrendingUp className="w-3 h-3" />
                      Vol 24h: ${Number(m.volume_24h || 0).toLocaleString()}
                    </span>
                    <span>
                      Liquidity: ${Number(m.liquidity || 0).toLocaleString()}
                    </span>
                    <span className="font-mono text-[10px] text-gray-600">{m.market_id}</span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {marketsLoading && (
        <div className="text-center py-4 text-gray-500 text-sm">
          <RefreshCw className="w-4 h-4 animate-spin inline mr-2" />
          Loading market data...
        </div>
      )}

      {/* AI Analysis */}
      <div className="bg-gray-900 rounded-lg border border-gray-800">
        <div className="px-4 py-3 border-b border-gray-800 flex items-center justify-between">
          <h3 className="text-sm font-medium text-gray-400 flex items-center gap-2">
            <Brain className="w-4 h-4" />
            AI Analysis
          </h3>
          <button
            onClick={handleAnalyze}
            disabled={analyzing}
            className="px-3 py-1.5 rounded-md text-xs font-medium bg-purple-600 text-white hover:bg-purple-500 disabled:opacity-50 flex items-center gap-1.5"
          >
            {analyzing ? (
              <>
                <RefreshCw className="w-3 h-3 animate-spin" />
                Analyzing...
              </>
            ) : analysis ? (
              <>
                <RefreshCw className="w-3 h-3" />
                Re-analyze
              </>
            ) : (
              <>
                <Brain className="w-3 h-3" />
                Analyze with Claude
              </>
            )}
          </button>
        </div>

        <div className="p-4">
          {!analysis && !analyzing && analysisLoaded && (
            <p className="text-sm text-gray-500 text-center py-4">
              Click "Analyze with Claude" to get an AI-powered assessment of this opportunity.
            </p>
          )}

          {analyzing && (
            <div className="text-center py-6">
              <RefreshCw className="w-6 h-6 animate-spin mx-auto text-purple-400 mb-2" />
              <p className="text-sm text-gray-400">Running Claude analysis...</p>
              <p className="text-xs text-gray-600 mt-1">This may take up to 60 seconds</p>
            </div>
          )}

          {analysis && !analyzing && (
            <div className="space-y-4">
              {/* Recommendation badge */}
              <div className="flex items-center gap-3">
                {analysis.recommendation === 'BUY' ? (
                  <div className="flex items-center gap-2 px-3 py-2 rounded-lg bg-emerald-900/30 border border-emerald-800/50">
                    <ShieldCheck className="w-5 h-5 text-emerald-400" />
                    <span className="text-emerald-400 font-bold text-sm">BUY</span>
                  </div>
                ) : (
                  <div className="flex items-center gap-2 px-3 py-2 rounded-lg bg-red-900/30 border border-red-800/50">
                    <ShieldX className="w-5 h-5 text-red-400" />
                    <span className="text-red-400 font-bold text-sm">DO NOT BUY</span>
                  </div>
                )}
                <div>
                  <p className="text-sm text-gray-300">
                    Confidence: <span className="font-mono font-bold">{(analysis.confidence_score * 100).toFixed(0)}%</span>
                  </p>
                  {analysis.model_used && (
                    <p className="text-[10px] text-gray-600">Model: {analysis.model_used}</p>
                  )}
                </div>
                {analysis.cost_usd > 0 && (
                  <span className="ml-auto text-[10px] text-gray-600">
                    Cost: ${analysis.cost_usd.toFixed(4)}
                  </span>
                )}
              </div>

              {/* Risk factors */}
              {analysis.risk_factors && analysis.risk_factors.length > 0 && (
                <div>
                  <p className="text-xs text-gray-500 mb-2">Risk Factors</p>
                  <div className="flex flex-wrap gap-1.5">
                    {analysis.risk_factors.map((risk, i) => (
                      <span
                        key={i}
                        className="px-2 py-0.5 rounded text-xs bg-yellow-900/30 text-yellow-400 border border-yellow-800/50"
                      >
                        {risk}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {/* Analysis text */}
              <div>
                <p className="text-xs text-gray-500 mb-2">Analysis</p>
                <div className="text-sm text-gray-300 leading-relaxed whitespace-pre-wrap bg-gray-800/30 rounded-lg p-3 border border-gray-700/50">
                  {analysis.analysis_text}
                </div>
              </div>

              {/* Timestamp */}
              {analysis.created_at && (
                <p className="text-[10px] text-gray-600">
                  Analyzed: {new Date(analysis.created_at).toLocaleString()}
                </p>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Execute panel */}
      <div className="bg-gray-900 rounded-lg border border-gray-800 p-4">
        <h3 className="text-sm font-medium text-gray-400 mb-3">Execute Trade</h3>

        <div className="flex items-end gap-4">
          <div className="flex-1">
            <label className="block text-xs text-gray-500 mb-1">
              Size (USDC) — Max: ${opp.max_executable_size?.toFixed(0)}
            </label>
            <input
              type="number"
              value={sizeInput}
              onChange={(e) => setSizeInput(e.target.value)}
              placeholder={`Auto (${opp.max_executable_size?.toFixed(0) || '—'})`}
              className="w-full bg-gray-800 border border-gray-700 rounded-md px-3 py-2 text-sm text-gray-200"
              min={0}
              max={opp.max_executable_size}
            />
          </div>
          <button
            onClick={handleExecute}
            disabled={executing}
            className="px-6 py-2 rounded-md bg-emerald-600 text-white font-medium hover:bg-emerald-500 disabled:opacity-50 flex items-center gap-2"
          >
            <Play className="w-4 h-4" />
            {executing ? 'Executing...' : 'Execute'}
          </button>
        </div>

        {/* Risk warning */}
        {opp.max_executable_size < 10 && (
          <div className="mt-3 p-2 rounded bg-yellow-900/20 border border-yellow-800/50 text-yellow-300 text-xs flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 flex-shrink-0" />
            Low liquidity — max executable size is ${opp.max_executable_size?.toFixed(0)}.
            Slippage risk is elevated.
          </div>
        )}

        {/* Execution result */}
        {execResult && (
          <div
            className={`mt-3 p-3 rounded text-sm ${
              execResult.success
                ? 'bg-emerald-900/20 border border-emerald-800/50 text-emerald-300'
                : 'bg-red-900/20 border border-red-800/50 text-red-300'
            }`}
          >
            <p className="font-medium">
              {execResult.success ? 'Execution successful' : 'Execution failed'}
            </p>
            {execResult.message && <p className="mt-1 text-xs">{execResult.message}</p>}
            {execResult.error && <p className="mt-1 text-xs">{execResult.error}</p>}
            {execResult.mode && (
              <p className="mt-1 text-xs text-gray-400">Mode: {execResult.mode}</p>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
