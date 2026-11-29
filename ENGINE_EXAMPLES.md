# The engine's rules, as examples

Companion to `ENGINE_DESIGN.md`. Each example is one situation and the answer
the engine must give. Each is one test with the same letter and number, in
`api/tests/unit/test_engine_examples.py`. If an example reads wrong to
you, the rule is wrong; change it here first.

Examples marked **(decision N)** rest on a decision recorded in the design.
All four were decided on 2026-11-29 as written here.

Unless an example says otherwise:

- Today is **10 March**. February has 28 days.
- One current account holding **£1,000**.
- Salary plan: £2,000 in, monthly on the 25th.
- Phone plan: £30 out, monthly on the 15th.

## A. Plans and their expected payments

- **A1. Monthly.** Rent, £600, monthly, first date 1 January. Expected
  payments: 1 Jan, 1 Feb, 1 Mar, 1 Apr, and so on, £600 each.
- **A2. Month end.** A plan on the 31st, first date 31 January. Expected
  payments: 31 Jan, 28 Feb, 31 Mar, 30 Apr. A short month does not move the
  later ones to the 28th.
- **A3. Weekly.** £10, weekly, first date 3 March. Expected: 3, 10, 17, 24
  March.
- **A4. One-off.** Car service, £250, once, 18 March. One expected payment and
  no others.
- **A5. Instalments.** A £900 sofa in 3 monthly payments from 5 March.
  Expected: £300 on 5 Mar, 5 Apr, 5 May. Nothing in June.
- **A6. Instalments that don't divide.** £100 in 3 payments: £33.33, £33.33,
  £33.34. The total is always the amount agreed.
- **A7. A plan that has ended.** Gym, monthly on the 1st, ended 31 March. The
  last expected payment is 1 March.
- **A8. Card paid in full.** The card owes £400 and is paid in full on the
  20th from the current account. One expected payment: £400 out on 20 March.
- **A9. Card that owes nothing.** No expected payment.
- **A10. Card paid a fixed amount.** The card owes £400, paid £150 a month on
  the 20th. Expected: £150 on 20 Mar, £150 on 20 Apr, £100 on 20 May.

A card's repayment is worked out from what the card owes now. So it is never
overdue: if it was not paid, the card still owes it, and it is expected again.

## B. Paid or not paid

A transaction pays a plan if it goes the same way, is from the plan's payee,
and is between half and twice the amount. A plan with only a name you typed
("Car service") is paid only by a payee that shares a word with the name,
within £1 or 2% of the amount. The exact amount alone is not enough.

Money out pays the plan's latest date on or before it, if that one is still
owed: a late payment pays what is late. Only when nothing is owed does it
pay the next date early, by up to half the gap between payments (15 days for
a monthly plan, 3 for a weekly one, 7 for a one-off). Money in does the
opposite: it pays the next date if it is early enough, and only otherwise a
date that has passed, so pay is never expected twice. A one-off can be paid
up to 30 days after its date. Where two plans fit, the closer amount wins.

Income that has not arrived by its date is late from the next day.

- **B1. Still to come.** Phone due 15 March, no transaction. Not paid. It
  counts.
- **B2. Paid on the day.** Phone due today; a £30 transaction to the phone
  company arrived today. Paid. It does not count again. The next one is
  15 April.
- **B3. Paid early.** Phone due 15 March; £30 was taken today, 10 March. The
  15 March payment is paid and does not count.
- **B4. Overdue.** Water, £50, was due 9 March. No transaction. It is overdue
  and counts as if due today.
- **B5. Paid late.** Water was due 9 March; the transaction arrives on
  11 March. From then it is paid. April's is not affected.
- **B6. Late income.** Today is 29 March. Salary was expected on 25 March and
  has not arrived. It is late: shown, and not counted.
- **B6a. Income a day behind.** Today is 26 March and the salary expected on
  25 March has not arrived. It is late already: shown, and not counted. The
  next payday is 25 April.
- **B6b. Income early.** Salary expected on 25 March arrives on 20 March. The
  25 March payment is paid. Nothing more is expected on 25 March; the next
  salary is 25 April.
- **B6c. Income early after one not seen.** February's pay came with a
  bonus, £4,500, so it paid nothing. March's £2,000 arrives early, on
  20 March. It pays 25 March, not February, and the next payday is 25 April.
- **B7. Skip.** You skip the gym's 1 April payment. It does not count. 1 May
  still does.
- **B8. One transaction, one payment.** The weekly £10 was not paid on
  3 March. One £10 transaction arrives on 9 March. It pays the 3 March
  payment, which was late. The 10 March payment is still to come.
- **B8a. Late by more than half a month.** The gym is due on the 1st.
  February's £40 arrives on 17 February. It pays 1 February, not 1 March, so
  February is not counted twice and March is still to come.
- **B8b. Early only when nothing is owed.** February's phone was paid. A £30
  payment on 10 March pays 15 March, early. If February's had not been paid,
  the 10 March payment would pay February's instead.
- **B9. Different payee.** £30 to a different company on 15 March does not pay
  the phone plan.
- **B10. Close enough (decision 3).** Energy expected £120; the transaction is
  £95. Paid.
- **B11. Not close enough (decision 3).** Rent expected £600; £20 is sent to
  the landlord. Not paid. Rent still counts in full.
- **B11a. Too much.** Prime, £8.99 to Amazon. A £400 Amazon order does not
  pay it.
- **B11b. The closer amount wins.** Prime £8.99 and Music £10.99, both to
  Amazon on the 14th. A £10.99 payment pays Music.
- **B12. Corrected by hand.** The engine linked a transaction to Rent. You say
  it isn't rent. The link is removed, rent goes back to not paid, and the next
  sync does not put the link back.
- **B13. Linked by hand.** You say a transaction was the car service. It is
  paid from then on, whatever the payee text says.
- **B14. Overdue for one round only (decision 4).** Gym, £40, was due
  1 February and never paid. On 1 March the March payment falls due. From then
  only March's counts; February's is dropped.

- **B15. A plan you named yourself.** "Phone bill", £30, has no payee.
  £30.50 to "Vodafone Phone" pays it, because they share a word. A £40 "Gym"
  is not paid by £40 to J Smith, and "Car service", £250, is not paid by
  £250 to Kwik Fit: the check lists those as "might be", for you to link by
  hand (B13).
- **B16. A one-off stops counting after 30 days.** The car service was due
  on 7 January and never seen paid. It counts until 6 February, then it is
  still shown as overdue but no longer counted.

- **B17. A one-off is paid within 30 days.** "Holiday deposit", £100 on
  1 January. £100 to "Holiday Deposit Ltd" on 1 November does not pay it.

## C. The balance line

The line covers current accounts only. It starts at today's balance and moves
on each day an expected payment still counts.

- **C1. The plain case.** Rent £600 on 1 April is also planned. The line:
  £1,000 today, £970 on 15 March, £2,970 on 25 March, £2,370 on 1 April.
- **C2. Overdue comes off today.** Water, £50, is overdue. Today's point is
  £950.
- **C3. Paid things are not on the line.** Phone was taken today, so the bank
  balance is already £970. The line stays at £970 on 15 March.
- **C4. Late income is not on the line.** With B6, the line does not rise
  until the salary arrives or its next expected date, 25 April.
- **C5. Moving money to savings.** A plan moves £200 to savings on 28 March.
  The line drops by £200 that day.
- **C6. Card repayment.** With A8, the line drops by £400 on 20 March.
- **C7. Spending on the card.** With A8, you buy £50 on the card today. The
  line does not move today. The 20 March repayment becomes £450.
- **C9. Income that came early is not added again.** With B6b, the line does
  not rise on 25 March. Its next rise is 25 April.
- **C10. Instalments on the line.** Today is 1 March. With A5, the line drops by £300 on
  5 March, 5 April and 5 May, and not by £900 on any day.
- **C8. Two current accounts.** Account A holds £950 and account B holds £50.
  An £80 bill is due from B on 12 March. The line (both together) is £920 on
  12 March, and there is a warning that account B goes below £0 that day.

## D. Safe to spend

The lowest point of the balance line from today up to the next payday,
counting that day's bills and not that day's pay. Never below £0.
**(decision 1)**

- **D1. The plain case.** Only the phone is due before 25 March. Safe to
  spend: £970.
- **D2. A bill on payday.** Rent, £600, is due on 25 March, the same day as
  the salary. Safe to spend: £370.
- **D3. Overdue counts.** Water, £50, is overdue. Safe to spend: £920.
- **D4. Paid early is not counted twice.** Phone was taken today; the balance
  is £970. Safe to spend: £970.
- **D5. Income before a bill (decision 1).** £300 freelance income is expected
  on 12 March and a £1,100 bill on 14 March; no phone bill. The line is £1,300
  on the 12th and £200 on the 14th. Safe to spend: £200. Under today's rule it
  would be £0.
- **D6. Income after a bill.** The same, with the bill on 12 March and the
  income on 14 March. The line is −£100 on the 12th. Safe to spend: £0, with a
  warning that the balance goes below £0 on 12 March.
- **D11. Salary came early.** Today is 21 March. The salary arrived on
  20 March and the balance is £2,970. The next payday is 25 April. Rent £600
  is due 1 April and phone £30 on 15 April. Safe to spend: £2,340. No second
  salary is counted on 25 March.
- **D7. Late salary.** Today is 29 March, the balance is £400, and the salary
  expected on 25 March has not arrived. The next payday is 25 April. Rent £600
  is due 1 April and phone £30 on 15 April. Safe to spend: £0, with a warning
  for 1 April.
- **D8. Overdraft.** The account has a £500 overdraft. Safe to spend is the
  same as without it.
- **D9. Savings.** £5,000 in savings does not change safe to spend.
- **D10. No salary plan.** The line is read for the next 30 days.

## E. Payday and the pay cycle

- **E1. Paid early.** Salary was expected on 25 March and arrived on 24 March.
  Payday was 24 March, and the cycle started that day.
- **E2. Cycle end.** With E1, the cycle runs to 24 April, the day before the
  next expected payday.
- **E4. Late salary.** Today is 29 March and the salary expected on 25 March
  has not arrived. It is late, so a new cycle started on 25 March, the day it
  was expected, and runs to 24 April. On 25 March itself, with the salary
  still to come, the cycle that started on 25 February is still running.
- **E5. Late salary that then arrives.** Salary due on 25 March arrives on
  30 March. The cycle started on 25 March, and it still did once the salary
  came.
- **E3. Two incomes.** Salary on the 25th and a regular £300 on the 12th. Only
  the plan marked as salary sets payday.

## F. The kind of a transaction

- **F1.** £3 coffee from the current account: purchase.
- **F2.** £20 shoes on the credit card: purchase.
- **F3.** £200 leaves the current account and £200 arrives in your savings
  account the next day: both are transfers.
- **F4.** £400 leaves the current account and £400 arrives on the card: both
  are card repayments.
- **F5.** £600 to the landlord, linked to the Rent plan: bill.
- **F6.** £2,000 in, linked to the Salary plan: income.
- **F7.** £20 back from a shop: refund.
- **F7a.** £15 back from an airline, on the card: refund.
- **F10.** £20 to Dominos from the current account, and £20 from Mum into
  savings the next day. Nothing says they are one move: a purchase and
  income.
- **F11.** Your £2,000 salary arrives on the day £2,000 leaves savings
  marked "Current". The salary is income, never one side of a move.
- **F12.** £20 to Dominos from the current account, and a £20 refund from
  Zara on the card the next day: a purchase and a refund, not a card
  repayment. A card repayment reads as one on the card ("PAYMENT
  RECEIVED").
- **F8.** £150 to an ISA that is not connected. Only one side is visible. The
  bank labels it a transfer: transfer.
- **F9.** You change F1 to transfer. It stays a transfer after the next sync.

## G. Spending and budgets

This cycle's transactions: coffee £3 and groceries £50 from the current
account, shoes £20 on the card, rent £600, £200 to savings, £400 card
repayment.

- **G1. Spending.** Purchases only: £73.
- **G2. Spending with bills.** £673.
- **G3. Money out of the bank.** Everything that left the current account:
  £1,253. The shoes are not in it; they have not left the bank yet.
- **G4. Budget, under.** Groceries budget £200 for the cycle, £50 spent:
  £150 left.
- **G5. Budget, over.** £230 spent: £30 over.
- **G6. Bills and budgets.** Rent does not count against any budget.

A purchase turned into instalments is replaced by its payments everywhere.
You buy a £900 sofa on the card on 2 March and turn it into 3 payments of £300
on 5 March, 5 April and 5 May.

- **G10.** A transaction whose kind has not been decided is never counted
  or left out quietly: the total refuses it.
- **G7. Spending shows the payments.** The £900 is not in March's spending.
  Each £300 counts as a purchase, in the sofa's category, in the month it is
  paid.
- **G8. Budgets see the payments.** A Home budget of £400 has £300 against it
  in March, not £900.
- **G9. The card does not ask for it twice.** The card owes £1,300, of which
  £900 is the sofa, and is paid in full on the 20th. The expected card
  repayment on 20 March is £400. The sofa is paid only through its three
  payments.

## H. Net worth

- **H1.** Current £1,000, savings £5,000, house £300,000, card owes £400,
  mortgage owes £200,000. Net worth: £105,600.
- **H2.** You pay the £400 card from the current account. Net worth is
  unchanged.
- **H3.** You move £200 to savings. Net worth is unchanged.

## I. Claude's changes (decision 2)

- **I1.** Claude suggests lowering Rent to £500. Every number stays as it was
  until you accept.
- **I2.** Claude suggests adding a £45 bill. Every number stays as it was
  until you accept. (Today this would apply at once.)

## Not decided yet

These came up while writing the examples. None has an example above.

- **Split payments.** A tenant pays £1,000 rent as £600 and £400 in the same
  week. Today's engine adds them up. The rule "one transaction, one payment"
  does not allow it.
- **Refunds.** Does a £20 refund reduce spending, or sit apart? Today it sits
  apart.
