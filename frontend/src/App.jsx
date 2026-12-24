import { Suspense, lazy } from 'react';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { AuthProvider, useAuth } from './context/AuthContext';
import Layout from './components/Layout';

const Login = lazy(() => import('./pages/Login'));
const Register = lazy(() => import('./pages/Register'));
const Dashboard = lazy(() => import('./pages/Dashboard'));
const StockDetail = lazy(() => import('./pages/StockDetail'));
const Portfolio = lazy(() => import('./pages/Portfolio'));
const Explore = lazy(() => import('./pages/Explore'));
const Watchlist = lazy(() => import('./pages/Watchlist'));
const AiAdvisor = lazy(() => import('./pages/AiAdvisor'));
const AdminDashboard = lazy(() => import('./pages/AdminDashboard'));
const IntradayTrader = lazy(() => import('./pages/IntradayTrader'));
const ChartScanner = lazy(() => import('./pages/ChartScanner'));
const MLPredictor = lazy(() => import('./pages/MLPredictor'));
const AutoTrader = lazy(() => import('./pages/AutoTrader'));
const WalletBroker = lazy(() => import('./pages/WalletBroker'));
const TradeHistory = lazy(() => import('./pages/TradeHistory'));
const Settings = lazy(() => import('./pages/Settings'));

function PageLoader() {
  return (
    <div className="flex h-[60vh] items-center justify-center">
      <div className="w-8 h-8 rounded-full border-2 border-primary border-t-transparent animate-spin" />
    </div>
  );
}

function ProtectedRoute({ children, adminOnly = false }) {
  const { user, isAdmin } = useAuth();
  if (!user) return <Navigate to="/login" />;
  if (adminOnly && !isAdmin) return <Navigate to="/" />;
  return children;
}

function PublicRoute({ children }) {
  const { user } = useAuth();
  if (user) return <Navigate to="/" />;
  return children;
}

function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <Suspense fallback={<PageLoader />}>
          <Routes>
            <Route path="/login" element={<PublicRoute><Login /></PublicRoute>} />
            <Route path="/register" element={<PublicRoute><Register /></PublicRoute>} />

            <Route path="/" element={<ProtectedRoute><Layout /></ProtectedRoute>}>
              <Route index element={<Dashboard />} />
              <Route path="explore" element={<Explore />} />
              <Route path="portfolio" element={<Portfolio />} />
              <Route path="watchlist" element={<Watchlist />} />
              <Route path="advisor" element={<AiAdvisor />} />
              <Route path="intraday" element={<IntradayTrader />} />
              <Route path="chart-scanner" element={<ChartScanner />} />
              <Route path="ml-predictor" element={<MLPredictor />} />
              <Route path="auto-trader" element={<AutoTrader />} />
              <Route path="wallet" element={<WalletBroker />} />
              <Route path="history" element={<TradeHistory />} />
              <Route path="settings" element={<Settings />} />
              <Route path="stock/:symbol" element={<StockDetail />} />
              <Route path="admin" element={<ProtectedRoute adminOnly><AdminDashboard /></ProtectedRoute>} />
            </Route>

            <Route path="*" element={<Navigate to="/" />} />
          </Routes>
        </Suspense>
      </BrowserRouter>
    </AuthProvider>
  );
}

export default App;
