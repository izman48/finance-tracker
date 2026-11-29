"""The engine: what money is expected, whether it has happened, and what
that means for your balance.

Three things and one link:

- an Account holds money, or a debt;
- a Transaction is money that has moved;
- a Plan is money you expect to move, and lists its expected payments;
- a transaction pays an expected payment (the link).

Everything here is plain arithmetic over those. It reads no database and
knows nothing about screens, sign-in or sync. See ENGINE_DESIGN.md for the
rules and ENGINE_EXAMPLES.md for a worked example of each.
"""
