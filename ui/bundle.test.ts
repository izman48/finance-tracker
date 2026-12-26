import { gzipSync } from 'node:zlib'
import { beforeAll, describe, expect, it } from 'vitest'
import { build } from 'vite'

// The first visit downloads only the shell and the page it is on. Built for
// real, because it is the chunk settings that decide this: a module put in the
// wrong chunk pulls the charts into every page and nothing else notices.

declare const process: { env: Record<string, string | undefined>; cwd: () => string }

interface Chunk {
  type: 'chunk' | 'asset'
  fileName: string
  isEntry: boolean
  code: string
  imports: string[]
  moduleIds: string[]
}

let chunks: Map<string, Chunk>

/** What the browser fetches to run `start`: it and its static imports. */
function needed(...start: Chunk[]): Chunk[] {
  const seen = new Set<Chunk>()
  const visit = (chunk: Chunk) => {
    if (seen.has(chunk)) return
    seen.add(chunk)
    chunk.imports.forEach((file) => visit(chunks.get(file)!))
  }
  start.forEach(visit)
  return [...seen]
}
const entry = () => [...chunks.values()].find((c) => c.isEntry)!
const holding = (file: string) => [...chunks.values()].find((c) => c.moduleIds.some((id) => id.endsWith(file)))!
const kB = (list: Chunk[]) => list.reduce((sum, c) => sum + gzipSync(c.code).length, 0) / 1000
const modules = (list: Chunk[]) => list.flatMap((c) => c.moduleIds)

beforeAll(async () => {
  const nodeEnv = process.env.NODE_ENV
  process.env.NODE_ENV = 'production' // vitest's "test" would bundle React's dev build
  try {
    const result = await build({ mode: 'production', logLevel: 'silent', build: { write: false } })
    const output = (Array.isArray(result) ? result[0] : result) as unknown as { output: Chunk[] }
    chunks = new Map(output.output.filter((c) => c.type === 'chunk').map((c) => [c.fileName, c]))
  } finally {
    process.env.NODE_ENV = nodeEnv
  }
}, 60_000)

describe('what the first visit downloads', () => {
  it('the shell holds no page, charts, animation library or sample account', () => {
    const shell = modules(needed(entry()))
    expect(shell.some((id) => id.includes('node_modules/react-dom/'))).toBe(true) // the check sees modules
    expect(shell.filter((id) => /node_modules\/(recharts|d3-|gsap)|src\/pages\/\w+Page\.tsx|sampleAccount/.test(id))).toEqual([])
  })

  it('the sign-in page needs neither charts nor animations, and stays small', () => {
    const login = needed(entry(), holding('src/pages/LoginPage.tsx'))
    expect(modules(login).filter((id) => /node_modules\/(recharts|gsap)/.test(id))).toEqual([])
    expect(kB(login)).toBeLessThan(110)
  })

  it('the marketing page does not need the charts', () => {
    const home = needed(entry(), holding('src/pages/HomePage.tsx'))
    expect(modules(home).filter((id) => id.includes('node_modules/recharts'))).toEqual([])
    expect(kB(home)).toBeLessThan(160)
  })
})
