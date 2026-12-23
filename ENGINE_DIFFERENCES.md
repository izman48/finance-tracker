# The old engine and the new one on the same data

Step 3 of `ENGINE_DESIGN.md`. 34 situations were given to both engines: the
old one through the routes the screens use, the new one (`api/app/engine`)
directly. They agree on 16 and differ on 18.

Updated after the HQ review of PR 310 (2026-11-29); what changed is under
"Changed after review".

Every case is in `api/tests/integration/test_engine_compare.py`. That test
fails if a difference appears that is not listed here, or if a listed one
goes away. To see both answers for every case:

```bash
cd api && SHOW=1 .venv/bin/pytest tests/integration/test_engine_compare.py -q
```

Unless a case says otherwise: today is 10 March, one current account holds
£1,000, salary is £2,000 on the 25th (last paid 25 February), and the phone
is £30 on the 15th.

## Where the old engine is wrong (11)

No decision is needed for these. The new answer is the correct one.

| Situation | Old engine | New engine |
|---|---|---|
| A £50 bill is due today, not yet taken | Safe to spend takes it off. The chart does not show it | Both take it off |
| A £50 bill due today was taken today (balance £950) | Safe to spend £870: the bill is counted a second time | £920 |
| The phone, due on the 15th, was taken today (balance £970) | £940, and the chart still shows it on the 15th | £970, not on the chart |
| A weekly £10 was missed on the 3rd and paid on the 9th | Safe to spend £960, but the chart leaves out the £10 due today | £960, and the chart shows it today |
| A £50 bill was due yesterday and has not been taken | £970: the bill has vanished until next month | £920: it still counts, as due today |
| Salary due on the 25th arrived on the 20th; today is the 21st | Still expects £2,000 on the 25th. Safe to spend £2,970, ignoring rent on 1 April. Pay cycle started 25 February | Next payday 25 April. Safe to spend £2,340. Pay cycle started 20 March |
| Salary arrived a day early, on the 24th | The same mistake: a second salary on the 25th | Next payday 25 April; cycle started on the 24th |
| Payday is today and the salary has not arrived (balance £400, rent £600 on 1 April) | The chart leaves today's salary out, so it warns the account goes below £0 on 1 April | Salary is on the chart today; no warning |
| A one-off £250 was due on the 7th and is not paid | Safe to spend counts it today; the chart puts it on tomorrow | Both put it on today |
| £100 in three payments | £33.33 three times: £99.99 | £33.33, £33.33, £33.34 |
| A bill on the 31st, first due 31 January | 31 Jan, 28 Feb, then 28 March for good | 31 Jan, 28 Feb, 31 March |

The first five are one cause. The old engine has a bill's next date and
nothing that says whether it has been paid. The salary rows are the same
cause, for money in.

## Where the rule was changed on purpose (6)

These follow from decisions already made. They are listed so the size of
each change is visible.

| Situation | Old engine | New engine | Which decision |
|---|---|---|---|
| £300 comes in on the 12th, £1,100 goes out on the 14th | Safe to spend £0 | £200 | 1: income before payday counts |
| A regular £300 arrives on the 12th, phone £30 on the 15th | £970 | £1,000 | 1 |
| Rent of £600 was due yesterday; £20 went to the landlord | £950: rent is gone | £350: rent still counts | 3: at least half the amount, and overdue bills count |
| The gym, due 1 February and 1 March, was never taken | £970 | £930: March's counts, February's is dropped | 4: overdue for one round |
| The card owes £1,300, of which £900 is a sofa in three instalments | Card repayment £1,300 and the instalments too. Safe to spend £0, with a warning | Card repayment £400, plus the instalments. Safe to spend £300 | Instalments replace the purchase |
| The same sofa after its first payment (card owes £600) | Card repayment £600 and two more instalments: £1,200 for £600 owed | No card repayment; two instalments | Instalments replace the purchase |

## Mistakes in the new engine, now fixed (2)

**Salary a day or two behind.** Today is the 27th, the salary due on the
25th has not arrived, the balance is £400 and rent of £600 is due on 1 April.
The old engine says safe to spend is £0 and warns that the account goes
below £0 on 1 April. The new one waited three days before calling the salary
late, and until then said £400 with no warning. Decided 2026-11-29: use the
cautious answer. Income that has not arrived by its date is late from the
next day, and stops counting (example B6a). Every number now matches the old
engine. One small difference is left: the old engine stops counting the
salary at once but does not label it late until the fourth day; the new one
labels it late straight away.

**The pay cycle when salary is late.** Today is the 29th and the salary due
on the 25th has not arrived. The old engine starts a new cycle on the 25th.
The new one kept the February cycle running until pay arrived, which could
give a budget two months to cover. It now starts the cycle on the day the
salary was expected, once the salary is late (example E4). The two engines
agree on this case.

## Changed after review

HQ found that the new engine's matching was too loose in places. These
rules changed; each has an example and a test.

- **A payment out pays what is late first.** It pays the plan's latest date
  on or before it, if that one is still owed, and counts as early for the
  next date only when nothing is owed (examples B8, B8a, B8b). Before, the
  nearest date won, so a gym payment 16 days late paid next month's and
  February's was counted twice. Money in does the opposite and pays the
  next date first (B6c), or an unlinked bonus month would make an early
  salary pay last month and be expected again.
- **No more than twice the amount.** A payment pays a plan only if it is
  between half and twice the expected amount, and where two plans fit, the
  closer amount wins (B11a, B11b). Before, a £400 Amazon order could pay an
  £8.99 Prime plan and become a bill.
- **A plan with only a name you typed** (most one-offs and instalments, and
  bills you added by hand) is paid by a payee that shares a word with the
  name, within £1 or 2% of the amount (B15). The exact amount alone is not
  enough: £40 to a friend must not pay the gym. A payment of about the
  amount to another payee ("Car service" paid to KWIK FIT) is listed in the
  check as "might be", for you to link by hand. The half-amount rule needs
  the bank's payee, which is why the £250 one-off paid as £230 gives £490,
  as the old engine does.
- **A one-off not seen paid stops counting after 30 days** (B16), and can
  be paid only within those 30 days (B17). It has no next payment to take
  over, so before, it counted for ever and could be paid months later.
- **A move between your own accounts needs evidence:** a card, the bank
  calling it a transfer, or one side naming the other account. A card
  repayment also counts when the money arriving on the card reads as one
  ("PAYMENT RECEIVED"); a shop's refund on the card does not (F12). Same
  amount and two days apart is not enough, and money in that paid a plan is
  never one side (F10, F11). Before, £20 for a pizza and £20 from Mum into
  savings the next day were both called transfers.
- **The pay cycle start does not move when a late salary arrives** (E5).
- **A transaction with no kind is refused by the totals**, not dropped (G10).
- **Claude's changes you have not accepted are not seen.** A bill Claude
  changed is read as it was before; a payment Claude added is left out; a
  payment Claude removed still counts. Each is listed in the check's
  `left_out`. The app cannot yet ask you to accept every Claude change, only
  the ones that make figures look better, so this must be added before a
  screen moves.

## Where they agree (16)

Only the phone before payday. A bill paid two days late. Rent due on payday.
A bill before the income that would cover it (both say £0 and warn). Salary
four days late. A one-off paid less than its amount. No
salary plan. A one-off still to come. A one-off paid in full. Instalments
that divide evenly. A card paid in full, paid a fixed amount, and owing
nothing. A bill from a second account that cannot cover it (both warn).
Money in savings. A month of spending (purchases £73, with bills £673, out of
the bank £1,253).

Net worth is the same in all 34.

## What this did not compare

- **Finding plans in your history.** The old engine suggests bills from past
  transactions. The new centre does not do this yet.
- **Budgets and the long-term projection.** Not built into a comparison.
- **Changes made by Claude.** Tested on their own, not in the 34 cases.
- **Refunds and split payments.** Still open in `ENGINE_EXAMPLES.md`.
- **Your own accounts.** The cases here are written ones. See below.

## On your own data

`api/app/services/engine_reader.py` turns the data as it is stored today
into the new engine's accounts, plans and transactions. It is tested by
storing each of the 34 cases and reading it back: the answers are the same.

`GET /api/v1/analytics/engine-check` runs both engines on the signed-in
person's data. It returns:

- both answers (safe to spend, payday, pay cycle start, the line, late
  income) and the parts that differ;
- for every plan, the date that matters now and the transaction that paid
  it, or that none was found, and whether it still counts;
- recent transactions that look like a plan's payment but were not linked,
  with the reason, newest first and at most 200; "might be" marks a payment
  of about the amount of a plan you named yourself;
- the new engine's Coming up. The old one is worked out in the browser, so
  compare it with the app by eye;
- anything the reader could not carry across.

It changes no money data (working out which bill is a card's repayment can
save a link between the two, as the summary does), and only works from the
web session. It returns your payee names and amounts.

**For the owner only.** To use it, sign in to the app, open the browser
console and run the line below. Never paste a console command someone else
sends you: this one reads your sign-in token.

```js
fetch('/api/v1/analytics/engine-check', {headers: {Authorization: 'Bearer ' + localStorage.getItem('token')}}).then(r => r.json()).then(console.log)
```

What the reader cannot carry yet (each is listed in the result when it
applies): a card that is not repaid monthly in full or by a fixed amount; a
bill that is really a card's repayment (the card's own is used); a card
repayment you skipped (it is still counted until its date passes); the last
penny of instalments that have interest or a fee.

What it cannot know, because the old tables do not record it: that you
pressed Skip on a bill (the skipped payment will look missed, for one
round), and the true day of a bill that has already drifted to the 28th.
