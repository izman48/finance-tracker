"""Unit tests for manual assets and net-worth history reconstruction."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import event

from app.models import Account, AccountSetting, Asset, AssetFlow, AssetValuation, Transaction, User
from app.models import CommitmentRule
from app.models.commitment_rule import CommitmentStatus
from app.services import analytics_service as svc
from app.services.analytics.net_worth import _earliest_data_date
from tests.clock import CALENDAR_EDGE_DAYS, TODAY, earlier_this_month


def _user(db):
    u = User(email=f"nw-{datetime.now().timestamp()}@example.com", hashed_password="x")
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _account(db, user, balance, atype="TRANSACTION", name="Main"):
    a = Account(
        user_id=user.id,
        bank_connection_id=user.id,  # FK not enforced in sqlite test
        external_id=f"ext-{name}-{datetime.now().timestamp()}",
        provider_name="Test",
        account_type=atype,
        display_name=name,
        current_balance=Decimal(balance),
    )
    db.add(a)
    db.commit()
    db.refresh(a)
    return a


def _tx(db, account, amount, when, ttype="debit"):
    t = Transaction(
        account_id=account.id,
        external_id=f"tx-{account.id}-{when.isoformat()}-{ttype}-{amount}",
        transaction_type=ttype,
        amount=Decimal(str(amount)),
        currency="GBP",
        description="t",
        merchant_name="t",
        transaction_date=datetime.combine(when, datetime.min.time(), tzinfo=timezone.utc),
    )
    db.add(t)
    db.commit()
    return t


def _asset(db, user, name, values: dict[date, str]):
    a = Asset(user_id=user.id, name=name, asset_type="isa")
    db.add(a)
    db.flush()
    for valued_at, value in values.items():
        db.add(AssetValuation(asset_id=a.id, value=Decimal(value), valued_at=valued_at))
    db.commit()
    return a


class TestAssetsTotal:
    def test_latest_valuation_wins(self, db_session):
        user = _user(db_session)
        _asset(db_session, user, "S&S ISA", {
            TODAY - timedelta(days=60): "5000",
            TODAY: "6000",
        })
        assert svc.assets_total(db_session, user) == Decimal("6000")

    def test_as_of_uses_step_function(self, db_session):
        user = _user(db_session)
        _asset(db_session, user, "S&S ISA", {
            TODAY - timedelta(days=60): "5000",
            TODAY: "6000",
        })
        as_of = TODAY - timedelta(days=30)
        assert svc.assets_total(db_session, user, as_of=as_of) == Decimal("5000")

    def test_before_first_valuation_counts_zero(self, db_session):
        user = _user(db_session)
        _asset(db_session, user, "S&S ISA", {TODAY: "6000"})
        assert svc.assets_total(db_session, user, as_of=TODAY - timedelta(days=10)) == Decimal("0")

    def test_liability_negative_valuation_subtracts(self, db_session):
        """A liability is stored as a negative valuation and reduces the total."""
        user = _user(db_session)
        _asset(db_session, user, "S&S ISA", {TODAY: "6000"})
        loan = Asset(user_id=user.id, name="Car loan", asset_type="loan")
        db_session.add(loan)
        db_session.flush()
        db_session.add(AssetValuation(asset_id=loan.id, value=Decimal("-6800"), valued_at=TODAY))
        db_session.commit()
        assert svc.assets_total(db_session, user) == Decimal("-800")  # 6000 − 6800


class TestAssetDecomposition:
    def _flow(self, db, asset, amount, when):
        f = AssetFlow(asset_id=asset.id, amount=Decimal(str(amount)), flow_date=when)
        db.add(f)
        db.commit()
        return f

    def test_growth_is_delta_minus_flows(self, db_session):
        user = _user(db_session)
        today = svc._today()
        a = _asset(db_session, user, "ISA", {
            today - timedelta(days=200): "5000",
            today: "7000",
        })
        self._flow(db_session, a, 1500, today - timedelta(days=90))
        d = svc.asset_decomposition(db_session, user, months=6)
        assert d["assets_delta"] == Decimal("2000")
        assert d["contributions"] == Decimal("1500")
        assert d["growth"] == Decimal("500")
        assert d["flows_recorded"] == 1

    def test_flows_outside_the_window_are_ignored(self, db_session):
        user = _user(db_session)
        today = svc._today()
        a = _asset(db_session, user, "ISA", {today: "7000"})
        self._flow(db_session, a, 9999, today - timedelta(days=400))  # before window
        d = svc.asset_decomposition(db_session, user, months=6)
        assert d["contributions"] == Decimal("0")
        assert d["flows_recorded"] == 0

    def test_withdrawals_subtract_from_contributions(self, db_session):
        user = _user(db_session)
        today = svc._today()
        a = _asset(db_session, user, "ISA", {
            today - timedelta(days=100): "10000",
            today: "9500",
        })
        self._flow(db_session, a, -1000, today - timedelta(days=30))  # took £1k out
        d = svc.asset_decomposition(db_session, user, months=6)
        # Fell £500 despite a £1,000 withdrawal -> £500 of growth.
        assert d["assets_delta"] == Decimal("-500")
        assert d["contributions"] == Decimal("-1000")
        assert d["growth"] == Decimal("500")

    def test_scoped_to_the_user(self, db_session):
        user, other = _user(db_session), _user(db_session)
        today = svc._today()
        theirs = _asset(db_session, other, "Their ISA", {today: "5000"})
        self._flow(db_session, theirs, 5000, today - timedelta(days=10))
        d = svc.asset_decomposition(db_session, user, months=6)
        assert d["contributions"] == Decimal("0")
        assert d["flows_recorded"] == 0


class TestDerivedContribution:
    def _commit(self, db, user, direction, amount, cadence="monthly"):
        r = CommitmentRule(
            user_id=user.id, direction=direction, label=f"{direction}-{amount}",
            amount=Decimal(str(amount)), cadence=cadence,
            next_date=svc._today() + timedelta(days=7),
            status=CommitmentStatus.CONFIRMED.value,
        )
        db.add(r)
        db.commit()
        return r

    def test_income_minus_bills_minus_avg_spending(self, db_session):
        user = _user(db_session)
        acc = _account(db_session, user, 1000)
        self._commit(db_session, user, "income", 3200)
        self._commit(db_session, user, "expense", 1100)
        # Everyday spending: £600 in each of the last two complete months.
        today = svc._today()
        last_m = date(today.year, today.month, 1) - timedelta(days=1)
        prev_m = date(last_m.year, last_m.month, 1) - timedelta(days=1)
        _tx(db_session, acc, 600, last_m.replace(day=10), ttype="debit")
        _tx(db_session, acc, 600, prev_m.replace(day=10), ttype="debit")

        d = svc.derived_contribution(db_session, user)
        assert d["income_monthly"] == Decimal("3200.00")
        assert d["bills_monthly"] == Decimal("1100.00")
        # The evidence list matches the sampled window and sums to the average.
        assert len(d["sampled_months"]) == d["spending_months_sampled"]
        total = sum((m["total"] for m in d["sampled_months"]), Decimal(0))
        assert total / len(d["sampled_months"]) == d["avg_spending_monthly"]
        # £1,200 over the sampled complete months, averaged over the window.
        assert d["avg_spending_monthly"] > 0
        assert d["contribution"] == d["income_monthly"] - d["bills_monthly"] - d["avg_spending_monthly"]

    def test_current_partial_month_is_excluded_from_the_average(self, db_session):
        user = _user(db_session)
        acc = _account(db_session, user, 1000)
        # Big spend TODAY (partial month) must not drag the average.
        _tx(db_session, acc, 5000, svc._today(), ttype="debit")
        d = svc.derived_contribution(db_session, user)
        assert d["avg_spending_monthly"] == Decimal("0.00")

    def test_projection_derives_when_no_contribution_given(self, db_session):
        user = _user(db_session)
        _account(db_session, user, 1000)
        self._commit(db_session, user, "income", 2000)
        self._commit(db_session, user, "expense", 500)
        p = svc.net_worth_projection(db_session, user, annual_growth_pct=Decimal("0"))
        assert p["contribution_basis"] is not None
        assert p["monthly_contribution"] == Decimal("1500.00")
        # month 1 = 1000 + 1500
        assert p["timeline"][1]["value"] == Decimal("2500.00")

    def test_custom_monthly_spending_replaces_the_measured_average(self, db_session):
        """The user's own spending estimate overrides history entirely."""
        user = _user(db_session)
        acc = _account(db_session, user, 1000)
        self._commit(db_session, user, "income", 2000)
        self._commit(db_session, user, "expense", 500)
        # Heavy measured spending last month that the override must ignore.
        last_m = date(svc._today().year, svc._today().month, 1) - timedelta(days=1)
        _tx(db_session, acc, 5000, last_m.replace(day=10), ttype="debit")

        p = svc.net_worth_projection(
            db_session, user, annual_growth_pct=Decimal("0"),
            monthly_spending=Decimal("100"),
        )
        b = p["contribution_basis"]
        assert b["spending_source"] == "custom"
        assert b["spending_applied"] == Decimal("100.00")
        # Measurement still reported beside the applied estimate.
        assert b["avg_spending_monthly"] > Decimal("100")
        # Surplus = 2000 − 500 − 100 = 1400 → month 1 = 1000 + 1400.
        assert p["timeline"][1]["value"] == Decimal("2400.00")

    def test_subtract_spending_false_no_longer_skips_spending(self, db_session):
        """Owner, 2026-10-15 (T-12-0): the "no spending" scenario is gone.
        An old client's subtract_spending=False reads as budgets, then the
        measured average: spending is always subtracted."""
        user = _user(db_session)
        acc = _account(db_session, user, 1000)
        self._commit(db_session, user, "income", 2000)
        self._commit(db_session, user, "expense", 500)
        # Real everyday spending exists last month — must not affect the series.
        last_m = date(svc._today().year, svc._today().month, 1) - timedelta(days=1)
        _tx(db_session, acc, 800, last_m.replace(day=10), ttype="debit")

        p = svc.net_worth_projection(
            db_session, user, annual_growth_pct=Decimal("0"), subtract_spending=False,
        )
        basis = p["contribution_basis"]
        assert basis["spending_subtracted"] is True
        assert basis["spending_used"] == "average" and basis["budgets_fallback"] is True  # no budgets
        assert basis["spending_applied"] == basis["avg_spending_monthly"] > 0
        # The surplus is income − bills − the average, not income − bills.
        assert p["timeline"][1]["value"] < Decimal("2500.00")

    def test_custom_contribution_skips_derivation_and_allows_negative(self, db_session):
        user = _user(db_session)
        _account(db_session, user, 1000)
        p = svc.net_worth_projection(
            db_session, user,
            monthly_contribution=Decimal("-100"),
            annual_growth_pct=Decimal("0"),
        )
        assert p["contribution_basis"] is None
        assert p["timeline"][1]["value"] == Decimal("900.00")  # drawdown honoured

    def test_deficit_drains_cash_linearly_and_never_compounds(self, db_session):
        """A persistent deficit must NOT compound at the growth rate — that
        would model borrowing at +10%/yr and produce an exponential cliff."""
        user = _user(db_session)
        _account(db_session, user, 1000)
        p = svc.net_worth_projection(
            db_session, user,
            monthly_contribution=Decimal("-500"),
            annual_growth_pct=Decimal("10"),
        )
        # Cash drains first: 1000 → 500 → 0, then pure linear shortfall.
        assert p["timeline"][1]["value"] == Decimal("500.00")
        assert p["timeline"][2]["value"] == Decimal("0.00")
        assert p["timeline"][3]["value"] == Decimal("-500.00")
        # Ten years out the loss is exactly linear (120 × 500 − 1000), not
        # the ~×2 exponential the old model produced.
        ten_years = [pt for pt in p["timeline"] if pt["date"] == svc._add_months(svc._today(), 120)]
        assert ten_years and ten_years[0]["value"] == Decimal("-59000.00")

    def test_deficit_sells_investments_after_cash(self, db_session):
        user = _user(db_session)
        _account(db_session, user, 300)
        p = svc.net_worth_projection(
            db_session, user,
            monthly_contribution=Decimal("-100"),
            annual_growth_pct=Decimal("0"),
        )
        # 300 cash absorbs three months, then shortfall accrues linearly.
        assert p["timeline"][3]["value"] == Decimal("0.00")
        assert p["timeline"][5]["value"] == Decimal("-200.00")
        assert p["timeline"][3]["cash"] == Decimal("0.00")


class TestNetWorthProjection:
    def test_zero_growth_is_linear_contributions(self, db_session):
        user = _user(db_session)
        _account(db_session, user, 1000)
        p = svc.net_worth_projection(
            db_session, user,
            target_amount=Decimal("2200"),
            monthly_contribution=Decimal("100"),
            annual_growth_pct=Decimal("0"),
        )
        assert p["current_net_worth"] == Decimal("1000.00")
        # 1000 + 100/mo, no growth -> hits 2200 at month 12 exactly
        assert p["target_date"] == svc._add_months(svc._today(), 12)
        assert p["timeline"][0]["value"] == Decimal("1000.00")
        assert p["timeline"][1]["value"] == Decimal("1100.00")

    def test_bank_cash_is_held_flat_but_assets_compound(self, db_session):
        user = _user(db_session)
        _account(db_session, user, 10000)  # bank buffer: must NOT compound
        _asset(db_session, user, "ISA", {TODAY - timedelta(days=1): "10000"})
        p = svc.net_worth_projection(
            db_session, user, annual_growth_pct=Decimal("5"),
        )
        year_on = [pt for pt in p["timeline"] if pt["date"] == svc._add_months(svc._today(), 12)]
        # Bank stays 10000; the asset compounds to ~10500 → total ~20500.
        assert year_on and abs(year_on[0]["value"] - Decimal("20500")) < Decimal("2")
        assert p["bank_component"] == Decimal("10000.00")

    def test_per_asset_growth_override_and_flat_liability(self, db_session):
        user = _user(db_session)
        yesterday = TODAY - timedelta(days=1)
        fast = _asset(db_session, user, "Crypto", {yesterday: "1000"})
        fast.assumed_growth_pct = Decimal("12")
        loan = Asset(user_id=user.id, name="Car loan", asset_type="loan")
        db_session.add(loan)
        db_session.flush()
        db_session.add(AssetValuation(asset_id=loan.id, value=Decimal("-5000"), valued_at=yesterday))
        db_session.commit()

        p = svc.net_worth_projection(db_session, user, annual_growth_pct=Decimal("0"))
        year_on = [pt for pt in p["timeline"] if pt["date"] == svc._add_months(svc._today(), 12)]
        # Crypto at 12% → ~1120; the loan (no override) held flat at −5000.
        assert year_on and abs(year_on[0]["value"] - Decimal("-3880")) < Decimal("2")
        by_name = {a["name"]: a["growth_pct"] for a in p["asset_assumptions"]}
        assert by_name["Crypto"] == Decimal("12")
        assert by_name["Car loan"] == Decimal("0")

    def test_asset_contribution_moves_cash_into_the_asset(self, db_session):
        # T-12-0 (owner P0): this test used to pin the bug, the ISA gaining
        # £500 a month "on top" as new money. A contribution only moves cash.
        user = _user(db_session)
        _account(db_session, user, 1000)
        isa = _asset(db_session, user, "ISA", {TODAY - timedelta(days=1): "10000"})
        isa.monthly_contribution = Decimal("500")
        db_session.commit()
        p = svc.net_worth_projection(db_session, user, annual_growth_pct=Decimal("0"))
        # No commitments or spending: cash pays the £500, the ISA gains it.
        assert p["timeline"][1]["value"] == Decimal("11000.00")
        assert p["timeline"][2]["value"] == Decimal("11000.00")
        assert p["timeline"][2]["assets"] == Decimal("11000.00")
        by_name = {a["name"]: a for a in p["asset_assumptions"]}
        assert by_name["ISA"]["monthly_contribution"] == Decimal("500.00")

    def test_a_holding_that_takes_no_contribution_moves_no_cash(self, db_session):
        # eng-a on #228: an unknown (flat) kind ignores its contribution, so
        # no cash moves either, and the surplus is never raised.
        user = _user(db_session)
        _account(db_session, user, 1000)
        boat = Asset(user_id=user.id, name="Boat", asset_type="not_a_type", assumed_growth_pct=Decimal("5"),
                     monthly_contribution=Decimal("200"))
        db_session.add(boat)
        db_session.flush()
        db_session.add(AssetValuation(asset_id=boat.id, value=Decimal("10000"), valued_at=TODAY - timedelta(days=1)))
        db_session.commit()
        p = svc.net_worth_projection(db_session, user, annual_growth_pct=Decimal("0"), spending_source="average")
        assert p["contribution_basis"]["contributions_monthly"] == Decimal("0.00")
        assert {p["timeline"][m]["value"] for m in range(6)} == {Decimal("11000.00")}

    def test_liability_paydown_clamps_at_zero_and_its_cash_stops(self, db_session):
        # T-12-0: paying down a debt is net worth neutral (cash down, debt
        # down), and once it is paid off neither the debt nor the cash moves.
        user = _user(db_session)
        loan = Asset(user_id=user.id, name="Loan", asset_type="loan", monthly_contribution=Decimal("400"))
        db_session.add(loan)
        db_session.flush()
        db_session.add(AssetValuation(asset_id=loan.id, value=Decimal("-1000"), valued_at=TODAY - timedelta(days=1)))
        db_session.commit()
        p = svc.net_worth_projection(db_session, user, annual_growth_pct=Decimal("0"))
        # −1000 → −600 → −200 → 0 (clamped; you stop paying a paid-off loan)
        assert [p["timeline"][m]["assets"] for m in (1, 3, 4)] == [Decimal("-600.00"), Decimal("0.00"), Decimal("0.00")]
        assert {p["timeline"][m]["value"] for m in range(6)} == {Decimal("-1000.00")}

    def test_surplus_occurrence_later_this_month_lands_in_month_one(self, db_session):
        user = _user(db_session)
        db_session.add(CommitmentRule(
            user_id=user.id, direction="income", label="Pay", amount=Decimal("1000"),
            cadence="monthly", next_date=svc._today() + timedelta(days=5),
            status=CommitmentStatus.CONFIRMED.value,
        ))
        db_session.commit()
        series = svc.monthly_surplus_series(db_session, user, 3, Decimal("0"))
        # One occurrence per month-window, starting with the one 5 days out.
        assert series == [Decimal("1000"), Decimal("1000"), Decimal("1000")]

    def test_target_already_reached_is_today(self, db_session):
        user = _user(db_session)
        _account(db_session, user, 5000)
        p = svc.net_worth_projection(
            db_session, user,
            target_amount=Decimal("4000"),
            monthly_contribution=Decimal("0"),
            annual_growth_pct=Decimal("-10"),  # shrinking — month 1 check would miss it
        )
        assert p["target_date"] == svc._today()

    def test_far_target_timeline_has_every_month_up_to_it(self, db_session):
        """A target more than 10 years out must not leave a gap between month
        120 and the target month (the chart drew it as a vertical jump)."""
        user = _user(db_session)
        _account(db_session, user, 0)
        p = svc.net_worth_projection(
            db_session, user,
            target_amount=Decimal("20000"),
            monthly_contribution=Decimal("100"),
            annual_growth_pct=Decimal("0"),
        )
        today = svc._today()
        # 100/mo from 0 reaches 20000 at month 200.
        assert p["target_date"] == svc._add_months(today, 200)
        dates = [pt["date"] for pt in p["timeline"]]
        # Today, then every month to the target plus six months of context.
        assert dates == [today] + [svc._add_months(today, m) for m in range(1, 207)]
        values = [pt["value"] for pt in p["timeline"]]
        assert all(b - a == Decimal("100.00") for a, b in zip(values, values[1:]))

    def test_unreachable_target_returns_none(self, db_session):
        user = _user(db_session)
        _account(db_session, user, 100)
        p = svc.net_worth_projection(
            db_session, user,
            target_amount=Decimal("100000000"),
            monthly_contribution=Decimal("10"),
            annual_growth_pct=Decimal("0"),
        )
        assert p["target_date"] is None
        # And the chart payload stays bounded (MAX_MONTHS + the today point).
        assert len(p["timeline"]) <= 601


class TestNetWorthHistory:
    @pytest.mark.parametrize("day", CALENDAR_EDGE_DAYS, ids=str)
    def test_bank_balance_reconstruction(self, db_session, today_is, day):
        today = today_is(day)
        user = _user(db_session)
        acc = _account(db_session, user, 1000)
        # Recent activity: spent 100, received 200 (both inside this month).
        _tx(db_session, acc, 100, earlier_this_month(today, 1), ttype="debit")
        _tx(db_session, acc, 200, earlier_this_month(today, 2), ttype="credit")

        history = svc.net_worth_history(db_session, user, months=1)
        today_point = history[-1]
        month_end = history[0]

        assert today_point["net_worth"] == Decimal("1000")
        # Before both transactions: 1000 - (200 - 100) = 900
        assert month_end["net_worth"] == Decimal("900")

    @pytest.mark.parametrize("day", CALENDAR_EDGE_DAYS, ids=str)
    def test_credit_account_subtracts_owed(self, db_session, today_is, day):
        today = today_is(day)
        user = _user(db_session)
        _account(db_session, user, 1000, name="Cur")
        card = _account(db_session, user, 250, atype="CREDIT_CARD", name="Card")
        # Spent 50 on the card this month: owed at last month-end = 200.
        _tx(db_session, card, 50, earlier_this_month(today, 1), ttype="debit")

        history = svc.net_worth_history(db_session, user, months=1)
        assert history[-1]["net_worth"] == Decimal("750")  # 1000 - 250
        assert history[0]["net_worth"] == Decimal("800")  # 1000 - 200

    def test_assets_included_stepwise(self, db_session):
        user = _user(db_session)
        _account(db_session, user, 100)
        # Use the code's own "today" (UTC) so the newest valuation is dated on
        # the same day the history's final point is computed for — otherwise a
        # local/UTC date-boundary drops it and the assertion flakes.
        today = svc._today()
        _asset(db_session, user, "ISA", {
            today - timedelta(days=400): "5000",
            today: "7000",
        })
        history = svc.net_worth_history(db_session, user, months=2)
        assert history[-1]["net_worth"] == Decimal("7100")
        assert history[0]["net_worth"] == Decimal("5100")


class TestEarliestDataDate:
    """The oldest day the user's data reaches: it starts the "all time" row."""

    def test_no_accounts(self, db_session):
        assert _earliest_data_date(db_session, _user(db_session)) is None

    def test_accounts_without_transactions(self, db_session):
        user = _user(db_session)
        for i in range(3):
            _account(db_session, user, 1, name=f"Empty {i}")
        assert _earliest_data_date(db_session, user) is None

    def test_oldest_of_many_accounts_some_empty(self, db_session):
        user = _user(db_session)
        accounts = [_account(db_session, user, 1, name=f"A{i}") for i in range(25)]
        for i, account in enumerate(accounts[:20]):
            _tx(db_session, account, 1, TODAY - timedelta(days=(i * 7) % 20))
            _tx(db_session, account, 1, TODAY - timedelta(days=30 + (i * 7) % 20))
        assert _earliest_data_date(db_session, user) == TODAY - timedelta(days=49)

    def test_ignores_excluded_accounts_and_other_users(self, db_session):
        user, other = _user(db_session), _user(db_session)
        account = _account(db_session, user, 1)
        excluded = _account(db_session, user, 1, name="Excluded")
        db_session.add(AccountSetting(user_id=user.id, account_id=excluded.id, role="excluded"))
        _tx(db_session, account, 1, TODAY - timedelta(days=10))
        _tx(db_session, excluded, 1, TODAY - timedelta(days=500))
        _tx(db_session, _account(db_session, other, 1, name="Other"), 1, TODAY - timedelta(days=900))
        assert _earliest_data_date(db_session, user) == TODAY - timedelta(days=10)

    @pytest.mark.parametrize("hour, minute", [(0, 0), (23, 30)])
    def test_keeps_the_stored_day_at_either_end_of_it(self, db_session, hour, minute):
        user = _user(db_session)
        tx = _tx(db_session, _account(db_session, user, 1), 1, date(2026, 6, 15))
        tx.transaction_date = datetime(2026, 6, 15, hour, minute, tzinfo=timezone.utc)
        db_session.commit()
        assert _earliest_data_date(db_session, user) == date(2026, 6, 15)

    def test_reads_the_oldest_row_of_each_account_in_one_query(self, db_session):
        """Sorting several accounts' rows by date, or one min() over them all,
        makes Postgres walk the date index through every other user's older
        rows. SQLite plans differently, so this pins the query's shape: one
        lookup by account, however many accounts there are."""
        user = _user(db_session)
        for i in range(25):
            _tx(db_session, _account(db_session, user, 1, name=f"A{i}"), 1, TODAY)
        user.id  # reload the user now, outside the recording
        seen: list[str] = []
        engine = db_session.get_bind()

        def record(_conn, _cursor, statement, *_args):
            if "transaction_date" in statement:
                seen.append(" ".join(statement.split()))

        event.listen(engine, "before_cursor_execute", record)
        try:
            _earliest_data_date(db_session, user)
        finally:
            event.remove(engine, "before_cursor_execute", record)

        assert len(seen) == 1
        assert "ORDER BY" not in seen[0]
        assert "transactions.account_id = accounts.id" in seen[0]
        assert "transactions.account_id IN" not in seen[0]


class TestNetWorthPosition:
    def _by_key(self, position):
        return {c["key"]: c for c in position["changes"]}

    def test_no_data_means_nothing_available(self, db_session):
        user = _user(db_session)
        position = svc.net_worth_position(db_session, user)
        assert position["net_worth"] == Decimal("0")
        assert position["since"] is None
        assert [c["key"] for c in position["changes"]] == ["1m", "3m", "6m", "1y", "all"]
        assert all(not c["available"] for c in position["changes"])

    def test_change_over_a_month_from_transactions(self, db_session):
        user = _user(db_session)
        acc = _account(db_session, user, 1000)
        today = svc._today()
        # Data starts 45 days ago; 2 weeks ago £300 came in and £50 went out.
        _tx(db_session, acc, 5, today - timedelta(days=45), ttype="debit")
        _tx(db_session, acc, 300, today - timedelta(days=14), ttype="credit")
        _tx(db_session, acc, 50, today - timedelta(days=13), ttype="debit")

        position = svc.net_worth_position(db_session, user)
        by = self._by_key(position)

        assert position["net_worth"] == Decimal("1000")
        assert position["since"] == today - timedelta(days=45)
        # A month ago the balance was 1000 − (300 − 50) = 750: up £250 / 33.3%.
        assert by["1m"]["available"] is True
        assert by["1m"]["from_value"] == Decimal("750")
        assert by["1m"]["change"] == Decimal("250")
        assert by["1m"]["change_pct"] == Decimal("33.3")
        # Three months back is before any data — not a change from "nothing".
        assert by["3m"]["available"] is False
        assert by["3m"]["change"] is None
        assert by["1y"]["available"] is False
        # All-time runs from the first transaction.
        assert by["all"]["available"] is True
        assert by["all"]["from_date"] == position["since"]
        assert by["all"]["change"] == Decimal("250")

    def test_decline_is_negative_and_uses_valuations(self, db_session):
        user = _user(db_session)
        _account(db_session, user, 100)
        today = svc._today()
        _asset(db_session, user, "Crypto", {
            today - timedelta(days=400): "5000",
            today - timedelta(days=100): "4000",
            today: "3000",
        })
        position = svc.net_worth_position(db_session, user)
        by = self._by_key(position)

        assert position["net_worth"] == Decimal("3100")
        assert position["since"] == today - timedelta(days=400)
        assert by["1y"]["available"] is True
        assert by["1y"]["from_value"] == Decimal("5100")
        assert by["1y"]["change"] == Decimal("-2000")
        assert by["1y"]["change_pct"] == Decimal("-39.2")
        assert by["3m"]["from_value"] == Decimal("4100")
        assert by["3m"]["change"] == Decimal("-1000")

    def test_no_percentage_from_a_negative_start(self, db_session):
        user = _user(db_session)
        acc = _account(db_session, user, 100)
        today = svc._today()
        # Two months ago the account was £400 overdrawn (100 − 500 in = −400).
        _tx(db_session, acc, 500, today - timedelta(days=20), ttype="credit")
        _tx(db_session, acc, 1, today - timedelta(days=70), ttype="debit")
        position = svc.net_worth_position(db_session, user)
        by = self._by_key(position)
        assert by["1m"]["from_value"] == Decimal("-400")
        assert by["1m"]["change"] == Decimal("500")
        assert by["1m"]["change_pct"] is None
