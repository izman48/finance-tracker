import { Link } from 'react-router-dom'
import { billPartsLine, cardBillLabel } from '../../lib/cardBill'
import { dateLong, gbp } from '../../lib/format'
import type { NextRepayment } from '../../types'

/** A credit card's next repayment in the Commitments list. It is worked out
 *  from the card, so it is set up on Wealth, but one payment can be skipped
 *  here like any other bill. */
export default function CardRepaymentRow({ repayment, onSkip }: {
  repayment: NextRepayment
  onSkip: (r: NextRepayment) => void
}) {
  const parts = billPartsLine(repayment.parts)
  return (
    <div className="p-4 flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
      <div className="min-w-0 flex-1 basis-40">
        <div className="font-medium text-slate-200 flex items-center gap-2">
          <span className="truncate">{cardBillLabel(repayment.label, Boolean(repayment.projected))}</span>
          <span className="chip-warn shrink-0">Card</span>
        </div>
        <div className="text-sm text-slate-500">
          Repayment · due {dateLong(repayment.due_date)}
          {parts && ` · ${parts}`}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <span className="font-semibold tnum text-slate-100">{gbp(repayment.amount)}</span>
        <button
          onClick={() => onSkip(repayment)}
          className="text-sm text-slate-500 hover:text-accent transition-colors"
          title={`Skip the ${dateLong(repayment.due_date)} payment (e.g. paid early)`}
        >
          Skip
        </button>
        <Link
          to="/networth"
          className="text-sm text-slate-500 hover:text-accent transition-colors"
          title="Change how this card is repaid"
        >
          Settings
        </Link>
      </div>
    </div>
  )
}
