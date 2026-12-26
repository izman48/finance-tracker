"""Applying many rules to many transactions gives `_rule_matches`' answers
without running every rule on every transaction."""
import random
from types import SimpleNamespace

import pytest

from app.models import CategoryRule, Transaction
from app.services import categorization

TEXTS = [
    "Tesco", "tesco stores", "TESCO 12", " Amex ", "Café 12", "İstanbul", "ß Straße",
    "a.b", "AB\nc", "", "   ", None,
]
PATTERNS = [
    "tesco", " TESCO ", "e", "a.b", "café 12", "i̇stanbul", "STRASSE", "ß straße",
    "", "^t", "s.*o", r"\d+$", ".", "(?=x)", "([unclosed", "x" * 199 + "|tesco",
]


def _rule(pattern, match_type="contains", match_field="any", category="Food", counts_as=None, source="manual"):
    return CategoryRule(pattern=pattern, match_type=match_type, match_field=match_field,
                        category=category, counts_as=counts_as, source=source)


def _tx(merchant, description, category=None, locked=False, counts_as=None, counts_locked=False):
    return Transaction(merchant_name=merchant, description=description, category=category, category_locked=locked,
                       counts_as_override=counts_as, counts_as_locked=counts_locked)


def _one_by_one(rules, transactions):
    """What apply_rules must leave behind: every rule tried in turn."""
    out = []
    for tx in transactions:
        hits = [r for r in rules if categorization._rule_matches(r, tx)]
        category, counts = tx.category, tx.counts_as_override
        if not tx.category_locked and hits and hits[0].category:
            category = hits[0].category
        if not tx.counts_as_locked:
            counts = next((r.counts_as for r in hits if r.counts_as), None)
        out.append((category, counts))
    return out


def _apply(monkeypatch, rules, transactions):
    monkeypatch.setattr(categorization, "active_rules", lambda db, user_id: rules)
    return categorization.apply_rules(None, "user", transactions)


@pytest.mark.parametrize("seed", range(20))
def test_same_answers_as_trying_every_rule(monkeypatch, seed):
    rnd = random.Random(seed)
    matched = 0
    for _ in range(50):
        rules = sorted((
            _rule(rnd.choice(PATTERNS), rnd.choice(["exact", "contains", "regex", "odd"]),
                  rnd.choice(["any", "merchant", "description"]), rnd.choice(["A", "B", "C", ""]),
                  rnd.choice([None, None, "transfer", "card_payment", "spending"]),
                  rnd.choice(["learned", "manual", "imported"]))
            for _ in range(rnd.randrange(12))
        ), key=categorization._precedence)
        transactions = [
            _tx(rnd.choice(TEXTS), rnd.choice(TEXTS), rnd.choice([None, "A", "Mine"]), rnd.random() < 0.3,
                rnd.choice([None, "transfer", "spending"]), rnd.random() < 0.3)
            for _ in range(12)
        ]
        index = categorization.RuleIndex(rules)
        for tx in transactions:
            hits = [r for r in rules if categorization._rule_matches(r, tx)]
            assert index.all(tx) == hits
            assert index.first(tx) is categorization.winning_rule(rules, tx)
            matched += len(hits)

        before = [(tx.category, tx.counts_as_override) for tx in transactions]
        expected = _one_by_one(rules, transactions)
        changed = _apply(monkeypatch, rules, transactions)
        assert [(tx.category, tx.counts_as_override) for tx in transactions] == expected
        assert changed == sum(b != e for b, e in zip(before, expected))
    assert matched > 100  # the cases do exercise matching


@pytest.fixture
def searches(monkeypatch):
    """Every regex search made, as the text searched. Matches nothing."""
    seen = []
    monkeypatch.setattr(categorization, "_compiled", lambda pattern: SimpleNamespace(search=seen.append))
    return seen


def test_each_distinct_text_is_searched_once_per_run(monkeypatch, searches):
    rules = [_rule("a", "regex"), _rule("b", "regex")]
    transactions = [_tx("Shop", "Card payment") for _ in range(100)]
    _apply(monkeypatch, rules, transactions)
    assert len(searches) == 4  # 2 rules x 2 texts, not x 100 transactions
    # Nothing decrypted is kept for the next run.
    _apply(monkeypatch, rules, transactions)
    assert len(searches) == 8


def test_rules_below_the_winner_are_not_searched(monkeypatch, searches):
    rules = [_rule("shop", "exact"), _rule("a", "regex")]
    _apply(monkeypatch, rules, [_tx("Shop", f"Card payment {i}") for i in range(100)])
    assert searches == []
