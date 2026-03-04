import { BrowserRouter, Routes, Route, NavLink } from 'react-router-dom';
import { useState, useEffect } from 'react';
import {
  BarChart3,
  Search,
  Play,
  Wallet,
  Activity,
  Settings,
  AlertTriangle,
} from 'lucide-react';
import ArbScanner from './components/polymarket/ArbScanner';
import OpportunityDetail from './components/polymarket/OpportunityDetail';
import ExecutionLog from './components/polymarket/ExecutionLog';
import Dashboard from './components/polymarket/Dashboard';
import { getHealth, connectAlerts, getAutoMode, setAutoMode } from './api/polymarket';

const NAV_ITEMS = [
  { path: '/', label: 'Dashboard', icon: BarChart3 },
  { path: '/scanner', label: 'Arb Scanner', icon: Search },
  { path: '/execution', label: 'Execution Log', icon: Play },
  { path: '/positions', label: 'Positions', icon: Wallet },
];

function App() {
  const [health, setHealth] = useState(null);
  const [alerts, setAlerts] = useState([]);
  const [killSwitch, setKillSwitch] = useState(false);
  const [autoMode, setAutoModeState] = useState(false);

  useEffect(() => {
    getHealth().then(setHealth).catch(() => setHealth({ status: 'error' }));
    getAutoMode().then((d) => setAutoModeState(d.enabled)).catch(() => {});

    const ws = connectAlerts((msg) => {
      if (msg.type === 'new_opportunity') {
        setAlerts((prev) => [msg.data, ...prev].slice(0, 20));
      }
    });

    return () => ws.close();
  }, []);

  return (
    <BrowserRouter>
      <div className="min-h-screen bg-gray-950 text-gray-100">
        {/* Top bar */}
        <header className="border-b border-gray-800 bg-gray-900/80 backdrop-blur-sm sticky top-0 z-50">
          <div className="max-w-screen-2xl mx-auto px-4 h-14 flex items-center justify-between">
            <div className="flex items-center gap-6">
              <h1 className="text-lg font-bold text-white flex items-center gap-2">
                <Activity className="w-5 h-5 text-emerald-400" />
                Polymarket Arb
              </h1>
              <nav className="flex gap-1">
                {NAV_ITEMS.map(({ path, label, icon: Icon }) => (
                  <NavLink
                    key={path}
                    to={path}
                    className={({ isActive }) =>
                      `px-3 py-1.5 rounded-md text-sm font-medium flex items-center gap-1.5 transition-colors ${
                        isActive
                          ? 'bg-gray-800 text-white'
                          : 'text-gray-400 hover:text-gray-200 hover:bg-gray-800/50'
                      }`
                    }
                  >
                    <Icon className="w-4 h-4" />
                    {label}
                  </NavLink>
                ))}
              </nav>
            </div>
            <div className="flex items-center gap-3">
              {/* Kill switch */}
              <button
                onClick={() => setKillSwitch(!killSwitch)}
                className={`px-3 py-1.5 rounded-md text-xs font-bold flex items-center gap-1.5 transition-colors ${
                  killSwitch
                    ? 'bg-red-600 text-white animate-pulse'
                    : 'bg-gray-800 text-gray-400 hover:text-red-400'
                }`}
              >
                <AlertTriangle className="w-3.5 h-3.5" />
                {killSwitch ? 'KILL ACTIVE' : 'Kill Switch'}
              </button>
              {/* Auto mode toggle */}
              <button
                onClick={() => {
                  const next = !autoMode;
                  setAutoMode(next)
                    .then(() => setAutoModeState(next))
                    .catch(() => {});
                }}
                className={`px-3 py-1.5 rounded-md text-xs font-bold flex items-center gap-1.5 transition-colors ${
                  autoMode
                    ? 'bg-purple-600 text-white'
                    : 'bg-gray-800 text-gray-400 hover:text-purple-400'
                }`}
              >
                {autoMode ? 'AUTO ON' : 'Auto Mode'}
              </button>
              {/* Status indicator */}
              <div className="flex items-center gap-2 text-xs">
                <span
                  className={`w-2 h-2 rounded-full ${
                    health?.status === 'ok' ? 'bg-emerald-400' : 'bg-red-500'
                  }`}
                />
                <span className="text-gray-500">
                  {health?.config?.execution_mode?.toUpperCase() || 'OFFLINE'}
                </span>
              </div>
            </div>
          </div>
        </header>

        {/* Alert banner */}
        {alerts.length > 0 && (
          <div className="bg-emerald-900/30 border-b border-emerald-800/50 px-4 py-2">
            <div className="max-w-screen-2xl mx-auto flex items-center gap-2 text-sm text-emerald-300">
              <Activity className="w-4 h-4 animate-pulse" />
              <span className="font-medium">New opportunity:</span>
              <span className="text-emerald-100 truncate">
                {alerts[0]?.description || 'Arbitrage detected'}
              </span>
              <span className="ml-auto text-emerald-400 font-mono">
                {alerts[0]?.annualized_roi
                  ? `${(alerts[0].annualized_roi * 100).toFixed(1)}% APY`
                  : ''}
              </span>
            </div>
          </div>
        )}

        {/* Main content */}
        <main className="max-w-screen-2xl mx-auto p-4">
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/scanner" element={<ArbScanner />} />
            <Route path="/scanner/:id" element={<OpportunityDetail />} />
            <Route path="/execution" element={<ExecutionLog />} />
            <Route path="/positions" element={<ExecutionLog showPositions />} />
          </Routes>
        </main>
      </div>
    </BrowserRouter>
  );
}

export default App;
