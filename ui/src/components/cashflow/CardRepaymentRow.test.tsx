import { isValidElement, type ReactElement, type ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import CardRepaymentRow from './CardRepaymentRow'
import type { NextRepayment } from '../../types'

const repayment: NextRepayment = { account_id: 'c1', label: 'Test Card', amount: 300, due_date: '2026-12-31' }

/** Every element in a tree, so a button's handler can be called without a DOM. */
function elements(node: ReactNode): ReactElement[] {
  if (Array.isArray(node)) return node.flatMap(elements)
  return isValidElement(node) ? [node, ...elements(node.props.children)] : []
}

describe('CardRepaymentRow', () => {
  it('shows the bill with Skip beside Settings', () => {
    const html = renderToStaticMarkup(
      <MemoryRouter><CardRepaymentRow repayment={repayment} onSkip={() => {}} /></MemoryRouter>,
    )
    expect(html).toContain('Test Card bill')
    expect(html).toMatch(/<button[^>]*title="Skip the [^"]*31[^"]*"[^>]*>Skip<\/button>/)
    expect(html).toContain('href="/networth"')
  })

  it('Skip passes the repayment on', () => {
    const onSkip = vi.fn()
    const button = elements(CardRepaymentRow({ repayment, onSkip })).find((e) => e.type === 'button')
    button!.props.onClick()
    expect(onSkip).toHaveBeenCalledWith(repayment)
  })
})
