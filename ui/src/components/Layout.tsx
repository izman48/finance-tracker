import { useEffect, useRef, useState } from 'react'
import { Outlet, Link, NavLink, useLocation } from 'react-router-dom'
import {
  LayoutGrid,
  Wallet,
  PieChart,
  TrendingUp,
  SlidersHorizontal,
  History,
  LogOut,
  ChevronDown,
  EyeOff,
  KeyRound,
  RefreshCw,
  Trash2,
} from 'lucide-react'
import { useAuth } from '../hooks/useAuth'
import { useAnonymize } from '../hooks/useAnonymize'
import { usePrefetchPages } from '../hooks/usePrefetchPages'
import AnnouncementBanner from './AnnouncementBanner'
import ChangePasswordModal from './ChangePasswordModal'
import DeleteAccountModal from './DeleteAccountModal'

// Home is the one-glance summary; the other three tabs are the three
// questions: am I okay right now / where did it go / am I getting richer.
// Commitments is a sub-page off Cashflow; Rules lives in the user menu (it's
// configuration, not a daily destination).
const NAV_LINKS = [
  { to: '/home', label: 'Home', icon: LayoutGrid },
  { to: '/dashboard', label: 'Cashflow', icon: Wallet },
  { to: '/insights', label: 'Spending', icon: PieChart },
  { to: '/networth', label: 'Wealth', icon: TrendingUp },
]

const MOBILE_TABS = NAV_LINKS

function Logo() {
  return (
    <Link to="/" className="flex items-center gap-2.5 group">
      <span className="w-8 h-8 rounded-xl bg-accent/15 border border-accent/30 flex items-center justify-center transition-shadow group-hover:shadow-glow">
        <svg viewBox="0 0 64 64" className="w-5 h-5">
          <path
            d="M14 44 L26 32 L34 38 L50 20"
            fill="none"
            stroke="#2DD4A7"
            strokeWidth="7"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <circle cx="50" cy="20" r="6" fill="#4AE3BB" />
        </svg>
      </span>
      <span className="font-display font-bold text-xl text-slate-100 tracking-tight">
        nilu<span className="text-accent">.</span>
      </span>
      <span className="px-1.5 py-0.5 rounded-md bg-sky2/15 border border-sky2/30 text-sky2 text-[10px] font-semibold uppercase tracking-wider">
        Beta
      </span>
    </Link>
  )
}

function UserMenu() {
  const { user, logout } = useAuth()
  const { anonymized, toggle: toggleAnon } = useAnonymize()
  const [open, setOpen] = useState(false)
  const [showChangePassword, setShowChangePassword] = useState(false)
  const [showDeleteAccount, setShowDeleteAccount] = useState(false)
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const close = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [])

  return (
    <div className="relative" ref={ref}>
      <button
        onClick={() => setOpen((o) => !o)}
        className="flex items-center gap-2 px-2.5 py-1.5 rounded-xl hover:bg-white/[0.06] transition-colors"
        aria-haspopup="menu"
        aria-expanded={open}
      >
        <span className="w-7 h-7 rounded-full bg-gradient-to-br from-accent/60 to-sky2/60 flex items-center justify-center text-xs font-bold text-ink-950 uppercase">
          {user?.email?.[0] ?? '?'}
        </span>
        <ChevronDown className="w-4 h-4 text-slate-500" />
      </button>
      {open && (
        <div className="absolute right-0 mt-2 w-60 card p-2 z-50">
          <div className="px-3 py-2 text-xs text-slate-500 truncate">{user?.email}</div>
          <NavLink
            to="/rules"
            onClick={() => setOpen(false)}
            className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-slate-300 hover:bg-white/[0.06]"
          >
            <SlidersHorizontal className="w-4 h-4" /> Rules
          </NavLink>
          <NavLink
            to="/changes"
            onClick={() => setOpen(false)}
            className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-slate-300 hover:bg-white/[0.06]"
          >
            <History className="w-4 h-4" /> Changes made by Claude
          </NavLink>
          <NavLink
            to="/privacy"
            onClick={() => setOpen(false)}
            className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-slate-300 hover:bg-white/[0.06]"
          >
            Privacy & beta terms
          </NavLink>
          <button
            onClick={() => {
              setOpen(false)
              toggleAnon()
            }}
            className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-slate-300 hover:bg-white/[0.06]"
          >
            <EyeOff className="w-4 h-4" /> {anonymized ? 'Show real numbers' : 'Anonymize numbers'}
          </button>
          <button
            onClick={() => {
              setOpen(false)
              setShowChangePassword(true)
            }}
            className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-slate-300 hover:bg-white/[0.06]"
          >
            <KeyRound className="w-4 h-4" /> Change password
          </button>
          <button
            onClick={() => {
              setOpen(false)
              setShowDeleteAccount(true)
            }}
            className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-slate-300 hover:bg-white/[0.06] hover:text-neg"
          >
            <Trash2 className="w-4 h-4" /> Delete account
          </button>
          <button
            onClick={() => {
              setOpen(false)
              logout()
            }}
            className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-slate-300 hover:bg-white/[0.06] hover:text-neg"
          >
            <LogOut className="w-4 h-4" /> Log out
          </button>
        </div>
      )}
      {showChangePassword && <ChangePasswordModal onClose={() => setShowChangePassword(false)} />}
      {showDeleteAccount && <DeleteAccountModal onClose={() => setShowDeleteAccount(false)} />}
    </div>
  )
}

export default function Layout() {
  const { isAuthenticated, isSyncing } = useAuth()
  const { anonymized, setAnonymized } = useAnonymize()
  const location = useLocation()
  usePrefetchPages()

  // Scroll back to the top on page change (mobile tab switches especially).
  // Not for the first page: after a reload that keeps its place (reloadScroll).
  const shown = useRef(location.pathname)
  useEffect(() => {
    if (shown.current === location.pathname) return
    shown.current = location.pathname
    window.scrollTo(0, 0)
  }, [location.pathname])

  return (
    <div className="min-h-screen flex flex-col">
      <AnnouncementBanner />
      <header className="sticky top-0 z-40 bg-ink-900/80 backdrop-blur-xl border-b border-white/[0.06]">
        <nav className="max-w-7xl mx-auto px-4 h-16 flex justify-between items-center">
          <Logo />

          {isAuthenticated ? (
            <>
              {/* Desktop nav (lg+: tablets keep the bottom tab bar) */}
              <div className="hidden lg:flex items-center gap-1">
                {NAV_LINKS.map(({ to, label, icon: Icon }) => (
                  <NavLink
                    key={to}
                    to={to}
                    className={({ isActive }) =>
                      `flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-sm transition-colors ${
                        isActive
                          ? 'bg-accent/15 text-accent font-medium'
                          : 'text-slate-400 hover:text-slate-100 hover:bg-white/[0.06]'
                      }`
                    }
                  >
                    <Icon className="w-4 h-4" />
                    {label}
                  </NavLink>
                ))}
              </div>
              <div className="flex items-center gap-2">
                {/* Unmissable while active, and its own off-switch. */}
                {anonymized && (
                  <button
                    onClick={() => setAnonymized(false)}
                    className="flex items-center gap-1.5 px-2 py-1 min-h-[44px] sm:min-h-0 rounded-lg bg-warn/15 border border-warn/30 text-warn text-xs font-semibold shrink-0"
                    title="Demo mode: anonymized. Tap to show your real data"
                    aria-label="Anonymized. Show your real data"
                  >
                    {/* Icon only on the narrowest phones, so the header fits at 320px (T-12-11). */}
                    <EyeOff className="w-3.5 h-3.5" aria-hidden="true" /> <span className="hidden min-[360px]:inline">Anonymized</span>
                  </button>
                )}
                <UserMenu />
              </div>
            </>
          ) : (
            <div className="flex items-center gap-2">
              <Link to="/login" className="btn-ghost">
                Log in
              </Link>
              <Link to="/register" className="btn-primary">
                Get started
              </Link>
            </div>
          )}
        </nav>
        {/* Post-login sync: banks can only be pulled while the session holds
            the user's encryption key, so it happens now rather than in the
            background. */}
        {isAuthenticated && isSyncing && (
          <div className="border-t border-accent/20 bg-accent/[0.07]">
            <div className="max-w-7xl mx-auto px-4 py-1.5 flex items-center gap-2 text-xs text-accent">
              <RefreshCw className="w-3.5 h-3.5 animate-spin" />
              Syncing your banks — figures update as data lands…
            </div>
          </div>
        )}
      </header>

      <main className={`flex-1 ${isAuthenticated ? 'pb-24 lg:pb-0' : ''}`}>
        <Outlet />
      </main>

      {/* Mobile bottom tab bar */}
      {isAuthenticated && (
        <nav
          className="lg:hidden fixed bottom-0 inset-x-0 z-40 bg-ink-900/90 backdrop-blur-xl border-t border-white/[0.08] safe-bottom"
          aria-label="Primary"
        >
          <div className="grid grid-cols-4">
            {MOBILE_TABS.map(({ to, label, icon: Icon }) => (
              <NavLink
                key={to}
                to={to}
                className={({ isActive }) =>
                  `flex flex-col items-center gap-1 py-2.5 text-[11px] transition-colors ${
                    isActive ? 'text-accent' : 'text-slate-500 hover:text-slate-300'
                  }`
                }
              >
                <Icon className="w-5 h-5" strokeWidth={2} />
                {label}
              </NavLink>
            ))}
          </div>
        </nav>
      )}

      <footer className={`border-t border-white/[0.06] py-8 ${isAuthenticated ? 'hidden lg:block' : ''}`}>
        <div className="max-w-7xl mx-auto px-4 text-center text-sm text-slate-600 space-y-2">
          <p>nilu. — know what you have, where it went, what's coming, and what you're worth.</p>
          <p><Link to="/privacy" className="hover:text-slate-300">Privacy</Link> · <Link to="/terms" className="hover:text-slate-300">Beta terms</Link> · Invite-only beta</p>
        </div>
      </footer>
    </div>
  )
}
