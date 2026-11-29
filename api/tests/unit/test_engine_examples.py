"""The engine's rules, one test per example in ENGINE_EXAMPLES.md.

Each test has the letter and number of its example. Section I (Claude's
suggestions) has no tests here: the engine only ever sees accepted data.
"""
from datetime import date, timedelta
from decimal import Decimal as D

from app.engine.kinds import decide_kinds, decided
from app.engine.line import Warning, balance_line, next_payday, pay_cycle, safe_to_spend, warnings
from app.engine.paid import counts, expected, is_late, is_overdue, settle
from app.engine.plans import amount_on, expected_dates
from app.engine.things import (
    BILL, CARD, CARD_REPAYMENT, CURRENT, IN, INCOME, MONTHLY, OUT, PURCHASE, REFUND, SAVINGS, TRANSFER, WEEKLY,
    Account, CardRepayment, Plan, Transaction,
)
from app.engine.totals import NoKind, budget, money_out_of_bank, net_worth, spending


def day(d: int, month: int = 3) -> date:
    return date(2027, month, d)  # a year in which February has 28 days


TODAY = day(10)


def current(balance=1000, id="current", **more) -> Account:
    return Account(id, id.title(), CURRENT, D(balance), **more)


def card(owes, amount=None) -> Account:
    return Account("card", "Card", CARD, D(owes), repayment=CardRepayment(20, "current", amount and D(amount)))


def plan(id, amount, first, direction=OUT, repeat=MONTHLY, payee="", account="current", **more) -> Plan:
    """payee None: a plan with only a name you typed."""
    return Plan(id, id.title(), f"{id} co" if payee == "" else payee, direction, D(amount), account, first, repeat, **more)


def salary(first=day(25)) -> Plan:
    return plan("salary", 2000, first, IN, payee="Employer Ltd", is_salary=True)


def phone(first=day(15)) -> Plan:
    return plan("phone", 30, first)


def tx(id, amount, on, payee, direction=OUT, account="current", **more) -> Transaction:
    return Transaction(id, account, on, D(amount), direction, payee, **more)


def look(plans, txs=(), today=TODAY, accounts=None):
    """Every expected payment that still matters, for the next 400 days."""
    return expected(accounts or [current()], list(plans), list(txs), today, today + timedelta(days=400))


def the(payments, plan_id, on):
    return next(p for p in payments if p.plan == plan_id and p.date == on)


def line(plans, txs=(), today=TODAY, accounts=None, until=None):
    accounts = accounts or [current()]
    points = balance_line(accounts, look(plans, txs, today, accounts), today, until or today + timedelta(days=60))
    return [(p.date, p.balance) for p in points]


def safe(plans, txs=(), today=TODAY, accounts=None) -> D:
    accounts = accounts or [current()]
    return safe_to_spend(accounts, look(plans, txs, today, accounts), today)


# --- A. Plans and their expected payments -------------------------------------

def test_A1_monthly():
    rent = plan("rent", 600, day(1, 1))
    assert expected_dates(rent, day(1, 4)) == [day(1, 1), day(1, 2), day(1, 3), day(1, 4)]
    assert amount_on(rent, day(1, 2)) == D(600)


def test_A2_month_end():
    assert expected_dates(plan("p", 10, day(31, 1)), day(30, 4)) == [day(31, 1), day(28, 2), day(31, 3), day(30, 4)]


def test_A3_weekly():
    assert expected_dates(plan("p", 10, day(3), repeat=WEEKLY), day(24)) == [day(3), day(10), day(17), day(24)]


def test_A4_one_off():
    assert expected_dates(plan("car", 250, day(18), repeat=None), day(31, 12)) == [day(18)]


def test_A5_instalments():
    sofa = plan("sofa", 300, day(5), total=D(900), times=3)
    dates = expected_dates(sofa, day(31, 12))
    assert dates == [day(5), day(5, 4), day(5, 5)]
    assert [amount_on(sofa, d) for d in dates] == [D(300)] * 3


def test_A6_instalments_that_dont_divide():
    p = plan("p", 0, day(5), total=D(100), times=3)
    assert [amount_on(p, d) for d in expected_dates(p, day(31, 12))] == [D("33.33"), D("33.33"), D("33.34")]


def test_A7_a_plan_that_has_ended():
    gym = plan("gym", 40, day(1, 1), end_date=day(31))
    assert expected_dates(gym, day(31, 12))[-1] == day(1)


def test_A8_card_paid_in_full():
    payments = look([], accounts=[current(), card(400)])
    assert [(p.date, p.amount, p.direction, p.account) for p in payments] == [(day(20), D(400), OUT, "current")]


def test_A9_card_that_owes_nothing():
    assert look([], accounts=[current(), card(0)]) == []


def test_A10_card_paid_a_fixed_amount():
    payments = look([], accounts=[current(), card(400, amount=150)])
    assert [(p.date, p.amount) for p in payments] == [(day(20), D(150)), (day(20, 4), D(150)), (day(20, 5), D(100))]


# --- B. Paid or not paid ------------------------------------------------------

def test_B1_still_to_come():
    p = the(look([phone()]), "phone", day(15))
    assert p.paid_by is None and counts(p, TODAY)


def test_B2_paid_on_the_day():
    payments = look([phone(first=day(10))], [tx("t", 30, day(10), "Phone Co")])
    assert the(payments, "phone", day(10)).paid_by == "t"
    assert not counts(the(payments, "phone", day(10)), TODAY)
    assert counts(the(payments, "phone", day(10, 4)), TODAY)


def test_B3_paid_early():
    txs = [tx("feb", 30, day(15, 2), "Phone Co"), tx("mar", 30, day(10), "Phone Co")]
    payments = look([phone(first=day(15, 2))], txs)
    assert the(payments, "phone", day(15)).paid_by == "mar"
    assert [p.date for p in payments if counts(p, TODAY)][0] == day(15, 4)


def test_B4_overdue():
    p = the(look([plan("water", 50, day(9))]), "water", day(9))
    assert is_overdue(p, TODAY) and counts(p, TODAY)


def test_B5_paid_late():
    payments = look([plan("water", 50, day(9))], [tx("t", 50, day(11), "Water Co")], today=day(11))
    assert the(payments, "water", day(9)).paid_by == "t"
    assert counts(the(payments, "water", day(9, 4)), day(11))


def test_B6_late_income():
    p = the(look([salary()], today=day(29)), "salary", day(25))
    assert is_late(p, day(29)) and not counts(p, day(29))


def test_B6a_income_a_day_behind():
    payments = look([salary()], today=day(26))
    p = the(payments, "salary", day(25))
    assert is_late(p, day(26)) and not counts(p, day(26))
    assert next_payday(payments, day(26)) == day(25, 4)


def test_B6c_income_early_after_one_not_seen():
    txs = [tx("feb", 4500, day(25, 2), "Employer Ltd", IN), tx("mar", 2000, day(20), "Employer Ltd", IN)]
    payments = look([salary(day(25, 1))], txs, today=day(21))
    assert the(payments, "salary", day(25)).paid_by == "mar"
    assert next_payday(payments, day(21)) == day(25, 4)


def test_B6b_income_early():
    payments = look([salary()], [tx("pay", 2000, day(20), "Employer Ltd", IN)], today=day(21))
    assert the(payments, "salary", day(25)).paid_by == "pay"
    assert next_payday(payments, day(21)) == day(25, 4)


def test_B7_skip():
    payments = look([plan("gym", 40, day(1, 4), skipped=frozenset({day(1, 4)}))])
    assert not counts(the(payments, "gym", day(1, 4)), TODAY)
    assert counts(the(payments, "gym", day(1, 5)), TODAY)


def test_B8_one_transaction_one_payment():
    weekly = plan("weekly", 10, day(3), repeat=WEEKLY)
    txs = [tx("t", 10, day(9), "Weekly Co")]
    on_the_9th = look([weekly], txs, today=day(9))
    assert the(on_the_9th, "weekly", day(3)).paid_by == "t"  # the missed one, paid late
    assert counts(the(on_the_9th, "weekly", day(10)), day(9))  # the 10th is still to come


def test_B8a_late_more_than_half_a_month():
    gym = plan("gym", 40, day(1, 2))
    txs = [tx("feb", 40, day(17, 2), "Gym Co")]
    payments = look([gym], txs, today=day(20, 2))
    assert the(payments, "gym", day(1, 2)).paid_by == "feb"
    assert the(payments, "gym", day(1)).paid_by is None and counts(the(payments, "gym", day(1)), day(20, 2))


def test_B8b_early_only_when_nothing_is_owed():
    txs = [tx("feb", 30, day(15, 2), "Phone Co"), tx("mar", 30, day(10), "Phone Co")]
    assert the(look([phone(first=day(15, 2))], txs), "phone", day(15)).paid_by == "mar"
    assert the(look([phone(first=day(15, 2))], txs[1:]), "phone", day(15, 2)).paid_by == "mar"


def test_B9_different_payee():
    payments = look([phone()], [tx("t", 30, day(15), "Other Co")], today=day(15))
    assert the(payments, "phone", day(15)).paid_by is None


def test_B10_close_enough():
    payments = look([plan("energy", 120, day(10))], [tx("t", 95, day(10), "Energy Co")])
    assert the(payments, "energy", day(10)).paid_by == "t"


def test_B11_not_close_enough():
    payments = look([plan("rent", 600, day(10), payee="Landlord")], [tx("t", 20, day(10), "Landlord")])
    p = the(payments, "rent", day(10))
    assert p.paid_by is None and counts(p, TODAY) and p.amount == D(600)


def test_B11a_too_much():
    prime = plan("prime", D("8.99"), day(14), payee="Amazon")
    payments = look([prime], [tx("order", 400, day(8), "Amazon")])
    assert the(payments, "prime", day(14)).paid_by is None


def test_B11b_the_closest_amount_wins():
    prime = plan("prime", D("8.99"), day(14), payee="Amazon")
    music = plan("music", D("10.99"), day(14), payee="Amazon")
    payments = look([prime, music], [tx("t", D("10.99"), day(14), "Amazon")], today=day(14))
    assert the(payments, "music", day(14)).paid_by == "t" and the(payments, "prime", day(14)).paid_by is None


def test_B15_a_plan_you_named_yourself():
    phone_bill = plan("phone bill", 30, day(7), repeat=None, payee=None)
    shared = look([phone_bill], [tx("t", D("30.50"), day(8), "Vodafone Phone")])
    assert the(shared, "phone bill", day(7)).paid_by == "t"
    gym = plan("gym", 40, day(1, 2), payee=None)
    friend = look([gym], [tx("t", 40, day(27, 2), "J Smith")], today=day(27, 2))
    assert the(friend, "gym", day(1, 2)).paid_by is None
    service = plan("car service", 250, day(7), repeat=None, payee=None)
    assert the(look([service], [tx("t", 250, day(8), "Kwik Fit")]), "car service", day(7)).paid_by is None


def test_B17_a_one_off_is_paid_within_30_days():
    deposit = plan("holiday deposit", 100, day(1, 1), repeat=None, payee=None)
    late = look([deposit], [tx("t", 100, day(1, 11), "Holiday Deposit Ltd")], today=day(2, 11))
    assert the(late, "holiday deposit", day(1, 1)).paid_by is None


def test_B16_a_one_off_stops_counting_after_30_days():
    service = plan("car service", 250, day(7, 1), repeat=None, payee=None)
    p = the(look([service], today=day(6, 2)), "car service", day(7, 1))
    assert counts(p, day(6, 2))
    p = the(look([service]), "car service", day(7, 1))
    assert is_overdue(p, TODAY) and not counts(p, TODAY)


def test_B12_corrected_by_hand():
    rent = plan("rent", 600, day(10), payee="Landlord")
    not_rent = tx("t", 600, day(10), "Landlord", not_plans=frozenset({"rent"}))
    assert the(look([rent], [not_rent]), "rent", day(10)).paid_by is None


def test_B13_linked_by_hand():
    car = plan("car", 250, day(18), repeat=None, payee="Garage")
    by_hand = tx("t", 250, day(10), "J SMITH", plan="car", plan_by_hand=True)
    assert the(look([car], [by_hand]), "car", day(18)).paid_by == "t"


def test_B14_overdue_for_one_round_only():
    payments = look([plan("gym", 40, day(1, 2))])
    assert [p.date for p in payments if p.date <= TODAY and counts(p, TODAY)] == [day(1)]


# --- C. The balance line ------------------------------------------------------

def test_C1_the_plain_case():
    plans = [salary(), phone(), plan("rent", 600, day(1, 4))]
    assert line(plans, until=day(1, 4)) == [
        (day(10), D(1000)), (day(15), D(970)), (day(25), D(2970)), (day(1, 4), D(2370)),
    ]


def test_C2_overdue_comes_off_today():
    assert line([salary(), phone(), plan("water", 50, day(9))])[0] == (TODAY, D(950))


def test_C3_paid_things_are_not_on_the_line():
    points = line([phone()], [tx("t", 30, day(10), "Phone Co")], accounts=[current(970)], until=day(24))
    assert points == [(TODAY, D(970))]


def test_C4_late_income_is_not_on_the_line():
    points = line([salary(), phone(first=day(15, 4))], today=day(29), until=day(25, 4))
    assert points == [(day(29), D(1000)), (day(15, 4), D(970)), (day(25, 4), D(2970))]


def test_C5_moving_money_to_savings():
    accounts = [current(), Account("savings", "Savings", SAVINGS, D(0))]
    to_savings = plan("to savings", 200, day(28), repeat=None)
    assert line([to_savings], accounts=accounts) == [(TODAY, D(1000)), (day(28), D(800))]


def test_C6_card_repayment():
    assert line([], accounts=[current(), card(400)]) == [(TODAY, D(1000)), (day(20), D(600))]


def test_C7_spending_on_the_card():
    assert line([], accounts=[current(), card(450)]) == [(TODAY, D(1000)), (day(20), D(550))]


def test_C8_two_current_accounts():
    accounts = [current(950, "a"), current(50, "b")]
    bill = plan("bill", 80, day(12), repeat=None, account="b")
    assert line([bill], accounts=accounts) == [(TODAY, D(1000)), (day(12), D(920))]
    found = warnings(accounts, look([bill], accounts=accounts), TODAY, day(31))
    assert found == [Warning("b", day(12), D(-30))]


def test_C9_income_that_came_early_is_not_added_again():
    early = [tx("pay", 2000, day(20), "Employer Ltd", IN)]
    points = line([salary(), phone(first=day(15, 4))], early, today=day(21), accounts=[current(2970)], until=day(25, 4))
    assert points == [(day(21), D(2970)), (day(15, 4), D(2940)), (day(25, 4), D(4940))]


def test_C10_instalments_on_the_line():
    sofa = plan("sofa", 300, day(5), total=D(900), times=3)
    assert line([sofa], today=day(1), until=day(30, 6)) == [
        (day(1), D(1000)), (day(5), D(700)), (day(5, 4), D(400)), (day(5, 5), D(100)),
    ]


# --- D. Safe to spend ---------------------------------------------------------

def test_D1_the_plain_case():
    assert safe([salary(), phone()]) == D(970)


def test_D2_a_bill_on_payday():
    assert safe([salary(), phone(), plan("rent", 600, day(25))]) == D(370)


def test_D3_overdue_counts():
    assert safe([salary(), phone(), plan("water", 50, day(9))]) == D(920)


def test_D4_paid_early_is_not_counted_twice():
    assert safe([salary(), phone()], [tx("t", 30, day(10), "Phone Co")], accounts=[current(970)]) == D(970)


def test_D5_income_before_a_bill():
    freelance = plan("freelance", 300, day(12), IN, repeat=None)
    bill = plan("bill", 1100, day(14), repeat=None)
    assert safe([salary(), freelance, bill]) == D(200)


def test_D6_income_after_a_bill():
    freelance = plan("freelance", 300, day(14), IN, repeat=None)
    bill = plan("bill", 1100, day(12), repeat=None)
    plans = [salary(), freelance, bill]
    assert safe(plans) == D(0)
    assert Warning(None, day(12), D(-100)) in warnings([current()], look(plans), TODAY, day(25))


def test_D7_late_salary():
    plans = [salary(), plan("rent", 600, day(1, 4)), phone(first=day(15, 4))]
    accounts = [current(400)]
    assert safe(plans, today=day(29), accounts=accounts) == D(0)
    found = warnings(accounts, look(plans, today=day(29), accounts=accounts), day(29), day(25, 4))
    assert found[0] == Warning(None, day(1, 4), D(-200))


def test_D8_overdraft():
    assert safe([salary(), phone()], accounts=[current(overdraft=D(500))]) == D(970)


def test_D9_savings():
    accounts = [current(), Account("savings", "Savings", SAVINGS, D(5000))]
    assert safe([salary(), phone()], accounts=accounts) == D(970)


def test_D10_no_salary_plan():
    after_30_days = plan("later", 500, day(20, 4), repeat=None)
    assert safe([phone(), after_30_days]) == D(970)


def test_D11_salary_came_early():
    txs = [tx("phone", 30, day(15), "Phone Co"), tx("pay", 2000, day(20), "Employer Ltd", IN)]
    plans = [salary(), phone(), plan("rent", 600, day(1, 4))]
    assert safe(plans, txs, today=day(21), accounts=[current(2970)]) == D(2340)


# --- E. Payday and the pay cycle ----------------------------------------------

def cycle(plans, txs, today):
    return pay_cycle(plans, settle(plans, txs), look(plans, txs, today), today)


def test_E1_paid_early():
    start, _ = cycle([salary()], [tx("pay", 2000, day(24), "Employer Ltd", IN)], day(26))
    assert start == day(24)


def test_E2_cycle_end():
    _, end = cycle([salary()], [tx("pay", 2000, day(24), "Employer Ltd", IN)], day(26))
    assert end == day(24, 4)


def test_E5_late_salary_then_arrives():
    txs = [tx("feb", 2000, day(25, 2), "Employer Ltd", IN), tx("mar", 2000, day(30), "Employer Ltd", IN)]
    assert cycle([salary(day(25, 2))], txs, day(31))[0] == day(25)


def test_E3_two_incomes():
    other = plan("other", 300, day(12), IN)
    assert next_payday(look([salary(), other]), TODAY) == day(25)


def test_E4_late_salary():
    paid_in_february = [tx("pay", 2000, day(25, 2), "Employer Ltd", IN)]
    assert cycle([salary(day(25, 2))], paid_in_february, day(29)) == (day(25), day(24, 4))
    assert cycle([salary(day(25, 2))], paid_in_february, day(25))[0] == day(25, 2)


# --- F. The kind of a transaction ---------------------------------------------

ACCOUNTS = [current(), Account("savings", "Savings", SAVINGS, D(0)), card(0)]


def kinds(txs, plans=()):
    plans = list(plans)
    return decide_kinds(txs, ACCOUNTS, plans, settle(plans, txs))


def test_F1_purchase_from_the_current_account():
    assert kinds([tx("t", 3, day(10), "Cafe")]) == {"t": PURCHASE}


def test_F2_purchase_on_the_card():
    assert kinds([tx("t", 20, day(10), "Shoe Shop", account="card")]) == {"t": PURCHASE}


def test_F3_transfer_between_your_accounts():
    txs = [tx("out", 200, day(9), "Savings"), tx("in", 200, day(10), "Current", IN, "savings")]
    assert kinds(txs) == {"out": TRANSFER, "in": TRANSFER}


def test_F4_card_repayment():
    txs = [tx("out", 400, day(9), "Card Co"), tx("in", 400, day(9), "Payment received", IN, "card")]
    assert kinds(txs) == {"out": CARD_REPAYMENT, "in": CARD_REPAYMENT}


def test_F5_bill():
    rent = plan("rent", 600, day(10), payee="Landlord")
    assert kinds([tx("t", 600, day(10), "Landlord")], [rent]) == {"t": BILL}


def test_F6_income():
    assert kinds([tx("t", 2000, day(25), "Employer Ltd", IN)], [salary()]) == {"t": INCOME}


def test_F7_refund():
    txs = [tx("bought", 60, day(2), "Shoe Shop"), tx("back", 20, day(9), "Shoe Shop", IN)]
    assert kinds(txs)["back"] == REFUND


def test_F7a_money_in_on_a_card():
    assert kinds([tx("t", 15, day(9), "Airline", IN, "card")])["t"] == REFUND


def test_F10_same_amount_is_not_enough():
    txs = [tx("pizza", 20, day(9), "Dominos"), tx("mum", 20, day(10), "Mum", IN, "savings")]
    assert kinds(txs) == {"pizza": PURCHASE, "mum": INCOME}


def test_F11_salary_is_never_one_side_of_a_move():
    # The money leaving savings names the current account, so without the
    # salary's link the two would be taken for one move.
    txs = [tx("out", 2000, day(25), "Current", account="savings"), tx("pay", 2000, day(25), "Employer Ltd", IN)]
    assert kinds(txs, [salary()])["pay"] == INCOME
    assert kinds(txs)["pay"] == TRANSFER


def test_F12_a_refund_on_the_card_is_not_a_repayment():
    txs = [tx("pizza", 20, day(9), "Dominos"), tx("back", 20, day(10), "Zara", IN, "card")]
    assert kinds(txs) == {"pizza": PURCHASE, "back": REFUND}


def test_F8_transfer_to_somewhere_not_connected():
    assert kinds([tx("t", 150, day(10), "ISA Provider", bank_says_transfer=True)]) == {"t": TRANSFER}


def test_F9_your_choice_stays():
    chosen = tx("t", 3, day(10), "Cafe", kind=TRANSFER, kind_by_hand=True)
    assert kinds([chosen]) == {"t": TRANSFER}


# --- G. Spending and budgets --------------------------------------------------

RENT = plan("rent", 600, day(1), payee="Landlord")
CYCLE = (day(1), day(31))


def this_cycle(groceries=50):
    txs = [
        tx("coffee", 3, day(2), "Cafe", category="Eating out"),
        tx("groceries", groceries, day(3), "Supermarket", category="Groceries"),
        tx("shoes", 20, day(4), "Shoe Shop", account="card", category="Clothes"),
        tx("rent", 600, day(1), "Landlord", category="Housing"),
        tx("to savings", 200, day(5), "Savings"),
        tx("into savings", 200, day(5), "Current", IN, "savings"),
        tx("card out", 400, day(6), "Card Co"),
        tx("card in", 400, day(6), "Payment received", IN, "card"),
    ]
    return decided(txs, ACCOUNTS, [RENT], settle([RENT], txs))


def test_G1_spending():
    assert spending(this_cycle(), [RENT], *CYCLE) == D(73)


def test_G2_spending_with_bills():
    assert spending(this_cycle(), [RENT], *CYCLE, with_bills=True) == D(673)


def test_G3_money_out_of_the_bank():
    by_kind = money_out_of_bank(this_cycle(), ACCOUNTS, *CYCLE)
    assert sum(by_kind.values()) == D(1253)
    assert by_kind == {PURCHASE: D(53), BILL: D(600), TRANSFER: D(200), CARD_REPAYMENT: D(400)}


def test_G4_budget_under():
    assert budget(this_cycle(), [RENT], "Groceries", D(200), *CYCLE).left == D(150)


def test_G5_budget_over():
    assert budget(this_cycle(groceries=230), [RENT], "Groceries", D(200), *CYCLE).over == D(30)


def test_G6_bills_and_budgets():
    assert budget(this_cycle(), [RENT], "Housing", D(100), *CYCLE).spent == D(0)


SOFA = plan("sofa", 300, day(5), payee="Sofa Finance", total=D(900), times=3,
            replaces="sofa", card="card", category="Home")


def sofa_month():
    txs = [
        tx("sofa", 900, day(2), "Sofa Shop", account="card", category="Home"),
        tx("first payment", 300, day(5), "Sofa Finance"),
    ]
    return decided(txs, ACCOUNTS, [SOFA], settle([SOFA], txs))


def test_G10_a_transaction_without_a_kind_is_refused():
    try:
        spending([tx("t", 3, day(2), "Cafe")], [], *CYCLE)
    except NoKind:
        return
    raise AssertionError("a transaction with no kind was counted or dropped")


def test_G7_spending_shows_the_payments():
    assert spending(sofa_month(), [SOFA], *CYCLE) == D(300)
    assert spending(sofa_month(), [SOFA], *CYCLE, category="Home") == D(300)


def test_G8_budgets_see_the_payments():
    home = budget(sofa_month(), [SOFA], "Home", D(400), *CYCLE)
    assert (home.spent, home.left) == (D(300), D(100))


def test_G9_the_card_does_not_ask_for_it_twice():
    payments = look([SOFA], accounts=[current(), card(1300)])
    assert [(p.date, p.amount) for p in payments if p.plan is None] == [(day(20), D(400))]


# --- H. Net worth -------------------------------------------------------------

def worth(current_balance, savings, card_owes):
    accounts = [current(current_balance), Account("savings", "Savings", SAVINGS, D(savings)), card(card_owes)]
    return net_worth(accounts, owned=[D(300000)], owed=[D(200000)])


def test_H1_net_worth():
    assert worth(1000, 5000, 400) == D(105600)


def test_H2_paying_the_card_changes_nothing():
    assert worth(600, 5000, 0) == worth(1000, 5000, 400)


def test_H3_moving_to_savings_changes_nothing():
    assert worth(800, 5200, 400) == worth(1000, 5000, 400)
