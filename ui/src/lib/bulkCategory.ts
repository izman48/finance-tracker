import axios from 'axios'

/** The API's cap on one bulk category change (BULK_CATEGORY_MAX). */
export const BULK_CATEGORY_MAX = 1000

export const BULK_CATEGORY_TOO_MANY =
  `You can change up to ${BULK_CATEGORY_MAX.toLocaleString('en-GB')} transactions at a time. Nothing was changed.`

/** What to say when a bulk category change fails. The change is all or
 *  nothing, so a refusal (4xx) changed nothing; with no answer, or a server
 *  error, it may have been saved, and the page can't claim either. Empty for a
 *  demo-mode block, whose own toast already says why. */
export function bulkCategoryError(error: unknown): string {
  if (axios.isCancel(error)) return ''
  const status = (error as { response?: { status?: number } } | null)?.response?.status
  if (status === 404) return 'Some of these transactions no longer exist, so nothing was changed. Select them again.'
  if (status === 429) return 'Too many changes in a short time. Nothing was changed. Try again in a minute.'
  if (status && status < 500) return 'Couldn’t set the category. Nothing was changed.'
  return 'We couldn’t confirm the change. Either all of it was saved or none: check the list, then try again if needed.'
}
