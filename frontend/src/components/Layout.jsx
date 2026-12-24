import { Outlet, NavLink, useLocation } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { motion, AnimatePresence } from 'framer-motion';
import {
  LayoutDashboard, Compass, Briefcase, Star,
  Lightbulb, UserCircle, LogOut, Zap, ScanLine, BrainCircuit, Bot, Wallet, History, Settings
} from 'lucide-react';

export default function Layout() {
  const { user, logout } = useAuth();
  const location = useLocation();

  const navItems = [
    { to: '/',              icon: LayoutDashboard, label: 'Home'         },
    { to: '/explore',       icon: Compass,         label: 'Explore'      },
    { to: '/portfolio',     icon: Briefcase,       label: 'Portfolio'    },
    { to: '/watchlist',     icon: Star,            label: 'Watchlist'    },
    { to: '/advisor',       icon: Lightbulb,       label: 'AI Advisor'   },
    { to: '/intraday',      icon: Zap,             label: 'Intraday',    isNew: true },
    { to: '/chart-scanner', icon: ScanLine,        label: 'Chart Scan',  isNew: true },
    { to: '/ml-predictor',  icon: BrainCircuit,    label: 'ML Predict',  isNew: true },
    { to: '/auto-trader',   icon: Bot,             label: 'Auto Trader', isNew: true },
    { to: '/wallet',        icon: Wallet,          label: 'Wallet & Groww', isNew: true },
    { to: '/history',       icon: History,         label: 'Trade History' },
    { to: '/settings',      icon: Settings,        label: 'Settings' },
  ];

  const mobileNavItems = navItems.slice(0, 5);

  return (
    <div className="flex h-screen bg-bg overflow-hidden text-text-primary">

      {/* Desktop Sidebar */}
      <aside className="hidden md:flex flex-col w-64 bg-surface border-r border-border shrink-0 z-20">
        <div className="p-6 flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-primary flex items-center justify-center shadow-glow-primary">
            <Compass size={22} className="text-black" />
          </div>
          <div>
            <h1 className="font-bold text-lg leading-tight tracking-tight">MarketPulse</h1>
            <p className="text-xs text-primary font-mono tracking-widest uppercase">Pro Dashboard</p>
          </div>
        </div>

        <nav className="flex-1 px-4 py-4 space-y-1 overflow-y-auto">
          {navItems.map(({ to, icon: Icon, label, isNew }) => (
            <NavLink key={to} to={to} end={to === '/'}
              className={({ isActive }) => `
                flex items-center gap-4 px-4 py-3 rounded-xl font-medium transition-all duration-200 group
                ${isActive
                  ? 'bg-primary-dim text-primary shadow-glow-primary'
                  : 'text-text-secondary hover:bg-surface-hover hover:text-text-primary'}
              `}
            >
              <Icon size={20} className="transition-transform group-hover:scale-110 flex-shrink-0" />
              <span>{label}</span>
              {isNew && (
                <span className="ml-auto text-[9px] font-bold bg-primary text-black px-1.5 py-0.5 rounded-full">NEW</span>
              )}
            </NavLink>
          ))}
        </nav>

        <div className="p-4 border-t border-border mt-auto">
          <div className="flex items-center gap-3 mb-4 px-2">
            <div className="w-10 h-10 rounded-full bg-surface-hover flex items-center justify-center border border-border">
              <UserCircle className="text-text-secondary" size={24} />
            </div>
            <div className="flex-1 min-w-0">
              <p className="text-sm font-semibold truncate">{user?.name || 'Trader'}</p>
              <p className="text-xs text-text-secondary truncate">{user?.email}</p>
            </div>
          </div>
          <button onClick={logout}
            className="flex items-center justify-center gap-2 w-full py-2.5 rounded-xl text-text-secondary hover:bg-sell-dim hover:text-sell transition-all font-medium text-sm">
            <LogOut size={16} /> Sign Out
          </button>
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 flex flex-col min-w-0 overflow-hidden relative">
        <header className="h-16 md:h-20 border-b border-border bg-bg/80 backdrop-blur-md flex items-center justify-between px-4 md:px-8 z-10 shrink-0">
          <div className="md:hidden flex items-center gap-2">
            <div className="w-8 h-8 rounded-lg bg-primary flex items-center justify-center shadow-glow-primary">
              <Compass size={18} className="text-black" />
            </div>
            <h1 className="font-bold text-md tracking-tight">MarketPulse</h1>
          </div>
          <div className="hidden md:block">
            <h2 className="text-xl font-bold tracking-tight">
              Welcome back, {user?.name?.split(' ')[0] || 'Trader'} 👋
            </h2>
          </div>
          <div className="flex items-center gap-4">
            <div className="flex items-center gap-2 bg-surface px-3 py-1.5 rounded-full border border-border shadow-sm">
              <div className="w-2 h-2 rounded-full bg-buy animate-pulse" />
              <span className="text-xs font-mono font-medium text-text-secondary">NSE LIVE</span>
            </div>
            <div className="md:hidden w-9 h-9 rounded-full bg-surface border border-border flex items-center justify-center" onClick={logout}>
              <LogOut size={16} className="text-text-secondary" />
            </div>
          </div>
        </header>

        <main className="flex-1 overflow-x-hidden overflow-y-auto bg-bg pb-20 md:pb-0">
          <AnimatePresence mode="wait">
            <motion.div
              key={location.pathname}
              initial={{ opacity: 0, y: 15 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -15 }}
              transition={{ duration: 0.2, ease: 'easeOut' }}
              className="min-h-full p-4 md:p-8 max-w-7xl mx-auto"
            >
              <Outlet />
            </motion.div>
          </AnimatePresence>
        </main>
      </div>

      {/* Mobile Bottom Nav */}
      <nav className="md:hidden fixed bottom-0 left-0 right-0 bg-surface/90 backdrop-blur-lg border-t border-border z-50 pb-safe">
        <div className="flex items-center justify-around px-2 py-2">
          {mobileNavItems.map(({ to, icon: Icon, label }) => (
            <NavLink key={to} to={to} end={to === '/'}
              className={({ isActive }) => `
                flex flex-col items-center gap-1 p-2 rounded-xl transition-all w-14
                ${isActive ? 'text-primary' : 'text-text-secondary'}
              `}
            >
              {({ isActive }) => (
                <>
                  <div className={`p-1.5 rounded-full transition-all ${isActive ? 'bg-primary-dim shadow-glow-primary' : ''}`}>
                    <Icon size={20} />
                  </div>
                  <span className={`text-[10px] font-medium ${isActive ? 'font-bold' : ''}`}>{label}</span>
                </>
              )}
            </NavLink>
          ))}
          <NavLink to="/ml-predictor"
            className={({ isActive }) => `flex flex-col items-center gap-1 p-2 rounded-xl w-14 ${isActive ? 'text-primary' : 'text-text-secondary'}`}>
            {({ isActive }) => (
              <>
                <div className={`relative p-1.5 rounded-full ${isActive ? 'bg-primary-dim' : ''}`}>
                  <BrainCircuit size={20} />
                  <span className="absolute -top-1 -right-1 w-3 h-3 bg-primary rounded-full text-[6px] flex items-center justify-center text-black font-bold">N</span>
                </div>
                <span className="text-[10px] font-medium">ML</span>
              </>
            )}
          </NavLink>
        </div>
      </nav>
    </div>
  );
}