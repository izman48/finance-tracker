import { lazyPage, LazyPage } from './lazyPage'

// Every page, each downloaded when first needed. Import pages from here, never
// from ../pages directly: that would put the page back in the first download.
export const HomePage = lazyPage(() => import('../pages/HomePage'))
export const LoginPage = lazyPage(() => import('../pages/LoginPage'))
export const RegisterPage = lazyPage(() => import('../pages/RegisterPage'))
export const ForgotPasswordPage = lazyPage(() => import('../pages/ForgotPasswordPage'))
export const ResetPasswordPage = lazyPage(() => import('../pages/ResetPasswordPage'))
export const PrivacyPage = lazyPage(() => import('../pages/BetaInfoPage').then((m) => ({ default: m.PrivacyPage })))
export const TermsPage = lazyPage(() => import('../pages/BetaInfoPage').then((m) => ({ default: m.TermsPage })))
export const OverviewPage = lazyPage(() => import('../pages/OverviewPage'))
export const DashboardPage = lazyPage(() => import('../pages/DashboardPage'))
export const SpendingPage = lazyPage(() => import('../pages/SpendingPage'))
export const CommitmentsPage = lazyPage(() => import('../pages/CommitmentsPage'))
export const NetWorthPage = lazyPage(() => import('../pages/NetWorthPage'))
export const InvestmentsGraphPage = lazyPage(() => import('../pages/InvestmentsGraphPage'))
export const RulesPage = lazyPage(() => import('../pages/RulesPage'))
export const ChangesPage = lazyPage(() => import('../pages/ChangesPage'))
export const ImportSharedPage = lazyPage(() => import('../pages/ImportSharedPage'))
export const OAuthConsentPage = lazyPage(() => import('../pages/OAuthConsentPage'))
export const CallbackPage = lazyPage(() => import('../pages/CallbackPage'))
export const NotFoundPage = lazyPage(() => import('../pages/NotFoundPage'))

const PUBLIC: Record<string, LazyPage> = {
  '/': HomePage,
  '/login': LoginPage,
  '/register': RegisterPage,
  '/forgot-password': ForgotPasswordPage,
  '/reset-password': ResetPasswordPage,
  '/privacy': PrivacyPage,
  '/terms': TermsPage,
}
const SIGNED_IN: Record<string, LazyPage> = {
  '/home': OverviewPage,
  '/dashboard': DashboardPage,
  '/insights': SpendingPage,
  '/transactions': SpendingPage,
  '/commitments': CommitmentsPage,
  '/networth': NetWorthPage,
  '/networth/investments': InvestmentsGraphPage,
  '/rules': RulesPage,
  '/changes': ChangesPage,
  '/oauth/authorize': OAuthConsentPage,
  '/callback': CallbackPage,
}

/** The page a path will show, or undefined for one that needs no head start. */
export function pageAt(path: string, signedIn: boolean): LazyPage | undefined {
  const exact = path.replace(/(.)\/+$/, '$1')
  if (exact in PUBLIC) return PUBLIC[exact]
  return signedIn ? SIGNED_IN[exact] : exact in SIGNED_IN ? LoginPage : undefined
}

export function preloadPageAt(path: string, signedIn: boolean) {
  // A failure is handled when the page itself is shown.
  pageAt(path, signedIn)?.preload().catch(() => {})
}

/** Signed-in pages in the order they are likely to be opened: tabs first. */
export const SIGNED_IN_PAGES = [
  OverviewPage, DashboardPage, SpendingPage, NetWorthPage,
  CommitmentsPage, InvestmentsGraphPage, RulesPage, ChangesPage,
]
