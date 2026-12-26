import { describe, expect, it } from 'vitest'
import * as pages from './pages'
import appSource from '../App.tsx?raw'

describe('pageAt', () => {
  it('knows the page of every fixed route in App.tsx', () => {
    const routes = [...appSource.matchAll(/path="([a-z/-]+)"\s+element=\{\s*(?:<ProtectedRoute>\s*)?<(\w+)/g)]
      .filter(([, path, name]) => path !== '/' && name !== 'Navigate')
    expect(routes.length).toBeGreaterThan(14)
    for (const [, path, name] of routes) {
      expect(pages.pageAt(`/${path}`, true), path).toBe((pages as Record<string, unknown>)[name])
    }
    expect(pages.pageAt('/', false)).toBe(pages.HomePage)
  })

  it('goes to login for a signed-in page without a session', () => {
    expect(pages.pageAt('/dashboard', false)).toBe(pages.LoginPage)
    expect(pages.pageAt('/privacy/', false)).toBe(pages.PrivacyPage)
    expect(pages.pageAt('/no-such-page', false)).toBeUndefined()
  })
})
