import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { lazyPage } from './lazyPage'

describe('lazyPage', () => {
  it('shows a loading state first, and the page at once when its code is here', async () => {
    const Page = lazyPage(async () => ({ default: () => <h1>Wealth</h1> }))
    expect(renderToStaticMarkup(<Page />)).toContain('Loading')
    await Page.preload()
    expect(renderToStaticMarkup(<Page />)).toBe('<h1>Wealth</h1>')
  })

  it('downloads once, and asks again after a failure', async () => {
    const load = vi.fn().mockRejectedValueOnce(new Error('dropped')).mockResolvedValue({ default: () => null })
    const { preload } = lazyPage(load)
    const failed = [preload(), preload()]
    await expect(failed[0]).rejects.toThrow('dropped')
    await expect(failed[1]).rejects.toThrow('dropped')
    await preload()
    await preload()
    expect(load).toHaveBeenCalledTimes(2)
  })
})
