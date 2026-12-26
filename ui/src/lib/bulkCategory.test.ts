import axios from 'axios'
import { describe, expect, it } from 'vitest'
import { bulkCategoryError } from './bulkCategory'

const failed = (status: number) => ({ response: { status } })

describe('bulkCategoryError', () => {
  it.each([400, 404, 422, 429])('says nothing was changed when the API refused it (%i)', (status) => {
    expect(bulkCategoryError(failed(status))).toMatch(/nothing was changed/i)
  })

  it.each([
    ['a dropped connection', new axios.AxiosError('Network Error', 'ERR_NETWORK')],
    ['a server error', failed(500)],
    ['a proxy error', failed(502)],
  ])('does not claim nothing changed after %s', (_, error) => {
    expect(bulkCategoryError(error)).toMatch(/couldn’t confirm/)
    expect(bulkCategoryError(error)).not.toMatch(/nothing was changed/i)
  })

  it('leaves a demo-mode block to its own toast', () => {
    expect(bulkCategoryError(new axios.Cancel('anonymized-write-blocked'))).toBe('')
  })
})
