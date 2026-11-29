# The engine, starting from the problem

Status: **steps 1 to 3 done, nothing in use.** The centre is built in
`api/app/engine` and compared with the old engine in `ENGINE_DIFFERENCES.md`;
no screen reads it yet. Second version, 2026-11-29. The first
version started from the code we have and tidied it. This one starts from what
the engine is for. A section near the end says what was wrong with the first.

## What the engine is for

It answers four questions from a person's bank data:

1. How much can I spend before I'm next paid?
2. What will my balance be on a given day?
3. Where did my money go?
4. What am I worth?

## The whole model

There are three things and one link.

**Account.** A place that holds money, or a debt. It has a balance.

**Transaction.** Money that has moved. It is a fact from the bank. Each one has
exactly one kind: *purchase*, *bill*, *income*, *refund*, *transfer* (between
your own accounts) or *card repayment*.

**Plan.** Something you expect to happen with money: rent, salary, a
subscription, a one-off payment, a purchase split into instalments, paying off
a card. A plan says who, how much, in or out, which account, the first date,
how often it repeats, and how many times (once, N times, or until stopped).
From a plan you can list its **expected payments**: one date and one amount
each.

**Paid by.** The link. When an expected payment happens, a transaction arrives.
That transaction is marked as belonging to the plan. This is the piece the
current engine does not have, and most of what feels disconnected comes from
its absence.

## The rules

1. An expected payment is **paid** if a transaction is linked to its plan near
   its date. Otherwise it is **not paid**.
2. Not paid, date in the future: it is still to come.
3. Not paid, date has passed, money out: it is **overdue**. It still counts,
   as if due today, because the money has not left yet.
4. Not paid, date has passed, money in: it is **late**. It is shown and not
   counted, because the money has not arrived.
5. You can skip one expected payment. A skipped one does not count.
6. A new transaction is linked to a plan when it goes the same way, is from
   the plan's payee and is between half and twice the amount (a plan with
   only a name you typed needs a shared word and within £1 or 2%). Money
   out pays the latest date still owed, and only then the next date early;
   money in pays the next date first, so pay is never expected twice. A
   one-off can be paid up to 30 days after its date. One transaction pays one
   expected payment. You can correct a link by hand, and your correction
   stays.
7. A transaction's kind is decided at sync, and decided again when something
   it depends on changes (the other side of a move arrives, a link is made
   or removed). Until then it has no kind, and no total counts it. You can
   change it, and your choice stays.

## Every number on the screen

Each is one line of arithmetic over the model above.

| Number | How it is worked out |
|---|---|
| Balance line | Today's balance, then each day add or subtract the expected payments that still count |
| Safe to spend | The lowest point of the balance line up to the next payday, counting that day's bills and not that day's pay; never below £0 |
| Coming up | The next few expected payments that still count, overdue and late ones first |
| Payday | The day your salary plan was last paid; if not yet, its expected date |
| Pay cycle | From one payday to the day before the next; a late salary starts the cycle on its expected date |
| Spending | The total of purchases in a period (and bills too, if you choose) |
| Money out of the bank | Everything that left your current accounts in a period, by kind |
| Budget | A limit on purchases in one category for one pay cycle |
| Net worth | What you own minus what you owe |
| Long-term projection | Net worth, plus each month's expected income minus expected bills minus your average purchases |

Safe to spend, the forecast chart and Coming up all read the same balance
line, so they cannot disagree.

## What the code does today

Measured against the model, not against itself.

**There is no "paid by".** A bill is a repeating rule with a "next date". The
engine guesses whether it has been paid from the date alone. Tested with £1,000
cash, a £100 monthly bill and payday in 10 days:

| Case | What happens today | What should happen |
|---|---|---|
| Bill due today | Safe to spend takes it off; the chart does not show it | Both take it off until it is paid |
| Bill taken 2 days early | Counted a second time, until you press Skip | Marked paid, not counted |
| Bill due yesterday, bank has not taken it | Disappears; safe to spend goes back up | Overdue, still counted |

**A plan is stored as three different things.** Repeating bills and income are
"commitments". One-offs, instalments and a second kind of repeating payment are
"planned items". Card repayments are settings on the card. They are the same
idea, so every screen has to join them, and five places do it separately (four
on the server, one in the browser). They differ in small ways: whether today is
included, whether a card repayment is counted once or twice, how a weekly
amount becomes a monthly one.

**A transaction's kind is worked out again on every read**, by a chain of
checks under many names: noise, lens, counts-as override, excluded reason,
card settlement, card repayment, financed, match key. "Is this a bill?" is
answered by comparing cleaned-up payee text each time, not by a stored link.

**Nothing is worked out when bank data arrives.** New repeating payments are
only looked for when the Commitments page is opened. Payday is taken from the
calendar, not from when the salary landed.

**The words have drifted.** The same idea has several names (commitment,
planned item, planned event, repayment event, scheduled outflow, occurrence).
Comments in the engine carry 158 references to tickets and review threads
("T-08-21b", "sec on #121", "D5"). They explain how the code got here, not
what it does.

**Rules about Claude sit inside the money maths.** A change Claude makes
through the assistant counts at once if it makes your figures worse, and waits
for your approval if it makes them better. That one rule is a 428-line file and
reaches into eight others, including safe to spend itself.

What is sound and should not be touched: sign-in, encryption, bank sync, the
record of changes with undo, and the tests around them.

## One hard limit

The server can only read your amounts and payee names while you are signed in.
That is a deliberate security choice and it stays. It means two things here:
linking and kinds are worked out when you sync (you are signed in then), and
existing data can only be moved into the new shape the next time you sign in,
not by a database script.

## What was wrong with the first version of this document

- It kept the three stored kinds of plan and added a layer to join them. The
  fix is to store one kind.
- It gave an expected payment six statuses. There are two questions: has it
  been paid, and has its date passed.
- It carried the Claude approval rule into the centre as a switch on every
  calculation.
- It kept the "count the larger of the two" rule for a card repayment that
  exists twice. If a payment is recorded twice, one record is wrong; remove it.
- Its first step was a loading change for speed. Speed is not the problem.
- It judged each step by "the figures do not change". Some of the figures are
  wrong, so that test protects the mistakes.
- It used its own new jargon (snapshot, occurrence, view, effective date).

## Decisions

All four were decided on 2026-11-29, each as proposed below: safe to spend
includes income, Claude's changes are suggestions until accepted, and the
proposed answers to 3 and 4 stand.

1. **Safe to spend.** Today it is cash minus every bill before payday, and it
   ignores any income before payday. The proposal is the lowest point of the
   balance line before payday. These differ when other income arrives before a
   bill. The proposal is easier to explain and matches the chart; today's rule
   is more cautious.
2. **Claude's changes.** Proposed: anything Claude changes is a suggestion
   until you accept it, and the engine only ever sees accepted data. This is
   simpler and at least as safe, but it reverses an earlier choice (changes
   that make figures worse apply at once). I have read the summary of that
   rule, not every line of it.
3. **How close is "about the expected amount"?** Proposed: at least half.
   Tighter means a low energy bill stays "overdue"; looser means a small
   payment to the same payee can mark a large bill paid.
4. **How long does an overdue bill keep counting?** Proposed: until the same
   plan's next payment is due, so a cancelled subscription cannot count for
   ever.

Added after the HQ review: a one-off not seen paid counts for 30 days, then
stops counting (it has no next payment to take over from it).

## How to build it

Write the centre new, small, and beside the old engine. Do not port.

1. **Write the rules as examples first**, in plain words: "rent due today,
   not yet taken, still comes off safe to spend". These are in
   `ENGINE_EXAMPLES.md`; each becomes one test.
2. **Build the centre**: plans and their expected payments, the paid-by link,
   the balance line. Nothing else. It reads accounts, transactions and plans
   and returns numbers. It knows nothing about screens, Claude or sync.
3. **Run both engines on the same data** and list every difference. Each one
   is either an old mistake or a new one; decide which, in writing. Done for
   34 written cases, in `ENGINE_DIFFERENCES.md`. For real accounts there is
   `GET /analytics/engine-check`, which needs the person signed in; it has
   not been run on real data yet.
4. **Move one screen at a time** to the new numbers, starting with Coming up
   and the chart, then safe to spend. The browser stops doing date and money
   maths. Before the first screen moves (from the HQ review):
   - run the check on real data and write down the reason for every
     difference, using its per-plan report;
   - let the app ask you to accept every change Claude makes, not only the
     ones that make figures look better;
   - move Claude's own tools (forecast, summary, plans) at the same time, so
     Claude and the screen give the same numbers;
   - move Home and Cashflow together, and demo mode with them;
   - tell the other beta users what will change.
5. **Move the data**: one plans table; link and kind stored on the
   transaction, set at sync. Old tables are copied across at next sign-in.
6. **Delete the old engine** when the last screen has moved.

## Words

Use: account, transaction, kind, plan, expected payment, paid, overdue, late,
skip, payday, pay cycle, purchase, bill, transfer, card repayment.

Stop using: commitment, planned item, planned event, repayment event,
scheduled outflow, occurrence, match key, noise, lens, counts-as override,
held, keep, savable.

Comments say what the code does and why. They do not cite tickets.
