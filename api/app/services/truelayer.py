"""TrueLayer Open Banking API service."""
import logging
from typing import Any
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from urllib.parse import urlencode

import httpx
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.psu_ip import current_psu_ip
from app.core.security import create_oauth_state
from app.models import User, Account, Transaction, BankConnection
from app.services import categorization
from app.services.categorization import category_from_provider
from app.services.provider_statements import log_statement_field_coverage, statement_owes, store_provider_statement

settings = get_settings()
logger = logging.getLogger(__name__)

# httpx logs each request's full URL at INFO, which names the provider's
# account and card ids and the query (sec, T-08-24): keep it to warnings.
logging.getLogger("httpx").setLevel(logging.WARNING)

# Every TrueLayer call is bounded (T-08-22, sec): a sync runs inside the
# request, under the sync lease and the MCP client's wait.
TRUELAYER_TIMEOUT_SECONDS = 10
TRUELAYER_TIMEOUT = httpx.Timeout(TRUELAYER_TIMEOUT_SECONDS)
# A transactions fetch can be slow (Amex took over 10 s, T-08-27): it alone
# gets longer. The sync budget and start margin are sized for it (banking.py).
TRANSACTIONS_TIMEOUT_SECONDS = 25
TRANSACTIONS_TIMEOUT = httpx.Timeout(TRANSACTIONS_TIMEOUT_SECONDS)
# The fallback window after a 403 on a longer fetch: Monzo serves only the
# last 90 days of its own (UK) date once consent is a few minutes old.
# Counted from the Europe/London date, with two days' margin (sec on #141:
# from the UTC date, 89 days landed on day 90 between 00:00 and 01:00 BST).
FALLBACK_DAYS = 88
BANK_TZ = ZoneInfo("Europe/London")
# Transaction ids per duplicate check, so a long history isn't one huge query.
ID_CHUNK = 1000


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fallback_from() -> datetime:
    """Midnight, London time, FALLBACK_DAYS before today's London date."""
    bank_today = _utcnow().astimezone(BANK_TZ).date()
    return datetime.combine(bank_today - timedelta(days=FALLBACK_DAYS), time.min, tzinfo=BANK_TZ)


def _unseen_transactions(db: Session, account_id, tl_transactions: list[dict[str, Any]]) -> list[Transaction]:
    """The fetched transactions not stored yet, as rows not added to the
    session. external_id is unique across all users, so an id any account
    holds is skipped, and one repeated in the fetch is taken once. Selects
    only the id: another user's row can't be decrypted here."""
    ids = list({tl_tx["transaction_id"] for tl_tx in tl_transactions})
    seen: set[str] = set()
    for start in range(0, len(ids), ID_CHUNK):
        chunk = ids[start:start + ID_CHUNK]
        seen.update(ext for (ext,) in db.query(Transaction.external_id).filter(Transaction.external_id.in_(chunk)))

    new = []
    for tl_tx in tl_transactions:
        if tl_tx["transaction_id"] in seen:
            continue
        seen.add(tl_tx["transaction_id"])
        # TrueLayer's transaction_type is uppercase, our enum lowercase.
        tx_type = tl_tx.get("transaction_type", "DEBIT").lower()
        new.append(Transaction(
            account_id=account_id,
            external_id=tl_tx["transaction_id"],
            transaction_type=tx_type,
            amount=abs(float(tl_tx["amount"])),
            currency=tl_tx.get("currency", "GBP"),
            description=tl_tx.get("description", ""),
            merchant_name=tl_tx.get("merchant_name"),
            category=category_from_provider(tl_tx.get("transaction_category"), tx_type),
            transaction_date=datetime.fromisoformat(tl_tx["timestamp"].replace("Z", "+00:00")),
        ))
    return new


def _data_headers(access_token: str) -> dict[str, str]:
    """Headers for a TrueLayer data call. X-PSU-IP only while the user is
    present (a sync they started in the web app, T-08-22); never logged."""
    headers = {"Authorization": f"Bearer {access_token}"}
    ip = current_psu_ip.get()
    if ip:
        headers["X-PSU-IP"] = ip
    return headers


def _status_and_code(e: httpx.HTTPStatusError) -> str:
    """The HTTP status and TrueLayer's `error` code: never the body, URL or tokens."""
    try:
        code = e.response.json().get("error")
    except Exception:
        code = None
    return f"{e.response.status_code} {code}" if isinstance(code, str) and code.isidentifier() else str(e.response.status_code)


def _describe(e: Exception) -> str:
    """For a log line: the HTTP status and TrueLayer's error code, or the
    exception type. Never its text, a URL, a body or a token."""
    return _status_and_code(e) if isinstance(e, httpx.HTTPStatusError) else type(e).__name__


def _log_list_failure(kind: str, bank_connection: BankConnection, e: Exception) -> None:
    """The accounts or cards list failed. A 501 is the bank not offering it
    (Amex has no accounts, Revolut no cards): expected, so INFO (T-08-28)."""
    if _not_offered(e):
        logger.info("%s not offered for connection %s", kind.capitalize(), bank_connection.id)
    else:
        logger.warning("Failed to fetch %s for connection %s: %s", kind, bank_connection.id, _describe(e))


def _not_offered(e: Exception) -> bool:
    """501: the bank doesn't offer this endpoint via TrueLayer."""
    return isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 501


def _log_skip(e: Exception, account) -> None:
    """One account skipped, by the caller's own internal ids only (sec,
    T-08-24). A 501 is the bank not offering it (Revolut card transactions
    via TrueLayer): expected, so quiet."""
    quiet = isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 501
    logger.log(
        logging.INFO if quiet else logging.WARNING,
        "Skipped an account's transactions: account %s, connection %s, %s %s",
        account.id, account.bank_connection_id, account.provider_name, _describe(e),
    )


class TrueLayerError(Exception):
    """A TrueLayer call failed. The message names TrueLayer's error code only;
    it never carries tokens, secrets, or response bodies. `status` and `code`
    (TrueLayer's `error`) are safe to log (T-08-27)."""

    def __init__(self, message: str = "", status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status, self.code = status, code


class ReauthRequired(TrueLayerError):
    """The connection's consent has lapsed or been revoked, so its refresh
    token can never work again. Only the user reconnecting the bank fixes it."""


class TrueLayerService:
    """Service for interacting with TrueLayer Open Banking API."""

    def __init__(self):
        self.client_id = settings.truelayer_client_id
        self.client_secret = settings.truelayer_client_secret
        self.redirect_uri = settings.truelayer_redirect_uri
        self.auth_url = settings.truelayer_auth_url
        self.api_url = settings.truelayer_api_url

    def get_auth_link(self, user_id: str, dek: bytes, provider_id: str | None = None) -> str:
        """
        Generate TrueLayer OAuth authorization URL.

        Args:
            user_id: The user ID to include in state parameter
            dek: The session data-encryption key, carried (server-encrypted)
                 in the state token so the callback can encrypt what it stores
            provider_id: Pre-select this bank, skipping TrueLayer's bank picker
                 (used to reconnect an existing connection)

        Returns:
            Authorization URL for the user to visit
        """
        # Permissions we're requesting (matching TrueLayer auth link builder)
        scopes = [
            "accounts",
            "balance",
            "cards",
            "direct_debits",
            "info",
            "offline_access",  # For refresh tokens
            "standing_orders",
            "transactions",
        ]

        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "scope": " ".join(scopes),
            "redirect_uri": self.redirect_uri,
            # Signed, short-lived state token (CSRF protection + hides user_id)
            "state": create_oauth_state(user_id, dek),
            "providers": "uk-ob-all uk-oauth-all",  # Live mode: removed uk-cs-mock
        }
        if provider_id and provider_id != "unknown":
            params["provider_id"] = provider_id

        query_string = urlencode(params)
        return f"{self.auth_url}?{query_string}"

    async def exchange_code_for_token(self, code: str) -> dict[str, Any]:
        """
        Exchange authorization code for access token.

        Args:
            code: Authorization code from callback

        Returns:
            Token response with access_token, refresh_token, expires_in
        """
        return await self._token_request({
            "grant_type": "authorization_code",
            "redirect_uri": self.redirect_uri,
            "code": code,
        })

    async def refresh_access_token(self, refresh_token: str | None) -> dict[str, Any]:
        """
        Refresh an expired access token.

        Args:
            refresh_token: The refresh token

        Returns:
            New token response

        Raises:
            ReauthRequired: there is no refresh token, or TrueLayer rejected it
                (consent expired or revoked) — the user must reconnect.
            TrueLayerError: any other token endpoint failure.
        """
        if not refresh_token:
            raise ReauthRequired("No refresh token; the bank must be reconnected")
        return await self._token_request({
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        })

    async def _token_request(self, grant: dict[str, str]) -> dict[str, Any]:
        """POST a grant to the token endpoint, translating OAuth errors.

        TrueLayer answers a refresh token it will never accept again (consent
        lapsed after 90 days, or revoked at the bank) with 400 invalid_grant.
        """
        async with httpx.AsyncClient(timeout=TRUELAYER_TIMEOUT) as client:
            response = await client.post(
                f"{self.auth_url}/connect/token",
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    **grant,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        if response.is_success:
            return response.json()

        try:
            error_code = str(response.json().get("error", "unknown_error"))
        except ValueError:
            error_code = "unknown_error"
        logger.warning(
            f"TrueLayer token request ({grant['grant_type']}) failed: "
            f"{response.status_code} {error_code}"
        )
        if error_code == "invalid_grant" and grant["grant_type"] == "refresh_token":
            raise ReauthRequired("Bank consent has expired or was revoked")
        raise TrueLayerError(
            f"TrueLayer token request failed ({response.status_code} {error_code})",
            status=response.status_code, code=error_code if error_code.isidentifier() else None,
        )

    async def _ensure_fresh_token(self, bank_connection: BankConnection, db: Session) -> None:
        """Refresh the connection's access token if it has expired.

        On ReauthRequired the dead refresh token is dropped (it can never work
        again, so keeping it only risks a leak) and the error re-raised; the
        connection then reports as needing reconnection and later syncs fail
        fast without calling TrueLayer.
        """
        if not bank_connection.access_token_expired:
            return

        logger.info(f"Refreshing expired token for bank connection {bank_connection.id}")
        tried = bank_connection.refresh_token
        try:
            token_data = await self.refresh_access_token(tried)
        except ReauthRequired:
            # Drop only the token TrueLayer rejected: if another sync rotated
            # it meanwhile, the new one is good (T-08-22, sec).
            db.refresh(bank_connection)
            if bank_connection.refresh_token is not None and bank_connection.refresh_token == tried:
                bank_connection.refresh_token = None
                db.commit()
            raise

        bank_connection.access_token = token_data["access_token"]
        bank_connection.refresh_token = token_data.get("refresh_token")
        bank_connection.token_expires_at = datetime.now(
            timezone.utc
        ) + timedelta(seconds=token_data["expires_in"])
        db.commit()

    async def get_provider_info(self, access_token: str) -> dict[str, Any]:
        """
        Get provider information from the access token.

        Args:
            access_token: Valid TrueLayer access token

        Returns:
            Provider information including provider_id and display_name
        """
        unknown = {"provider_id": "unknown", "display_name": "Unknown Bank"}

        async with httpx.AsyncClient(timeout=TRUELAYER_TIMEOUT) as client:
            # Try accounts first (most banks), then cards (AMEX/credit cards).
            for endpoint in ("accounts", "cards"):
                try:
                    response = await client.get(
                        f"{self.api_url}/data/v1/{endpoint}",
                        headers=_data_headers(access_token),
                    )
                    response.raise_for_status()
                    results = response.json().get("results", [])
                    if results:
                        provider = results[0].get("provider", {})
                        provider_id = provider.get("provider_id", "unknown")
                        if provider_id != "unknown":
                            logger.info(f"Resolved provider from {endpoint}: {provider_id}")
                            return {
                                "provider_id": provider_id,
                                "display_name": provider.get("display_name", "Unknown Bank"),
                            }
                except Exception as e:
                    logger.warning(f"Provider lookup via {endpoint} failed: {type(e).__name__}")

            logger.info("Could not resolve provider info; using defaults")
            return unknown

    async def revoke_connection(self, access_token: str | None, refresh_token: str | None) -> None:
        """End the connection at TrueLayer, so its tokens can no longer reach
        the user's bank data (sec T-12-10a). TrueLayer's documented call is
        `DELETE {auth}/api/delete` with the access token as bearer (it has no
        RFC 7009 revoke endpoint, sec on #244). An expired access token (401)
        is refreshed once with the refresh token and the delete retried.
        Best-effort, each call with the client timeout: a failure is logged
        by status or exception type, never with a token, and never raised."""
        try:
            status = await self._delete_connection(access_token) if access_token else 401
            if status == 401 and refresh_token:
                fresh = await self._token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})
                status = await self._delete_connection(fresh.get("access_token"))
            if status >= 400:
                logger.warning(f"Connection deletion at TrueLayer failed (continuing): HTTP {status}")
            else:
                logger.info("Deleted the connection at TrueLayer")
        except Exception as e:
            logger.warning(f"Connection deletion at TrueLayer failed (continuing): {type(e).__name__}")

    async def _delete_connection(self, access_token: str | None) -> int:
        if not access_token:
            return 401
        async with httpx.AsyncClient(timeout=TRUELAYER_TIMEOUT) as client:
            response = await client.delete(f"{self.auth_url}/api/delete", headers={"Authorization": f"Bearer {access_token}"})
        return response.status_code

    async def get_accounts(self, access_token: str) -> list[dict[str, Any]]:
        """
        Fetch all accounts from TrueLayer.

        Args:
            access_token: Valid TrueLayer access token

        Returns:
            List of account data
        """
        async with httpx.AsyncClient(timeout=TRUELAYER_TIMEOUT) as client:
            logger.info(f"Fetching accounts from {self.api_url}/data/v1/accounts")
            response = await client.get(
                f"{self.api_url}/data/v1/accounts",
                headers=_data_headers(access_token),
            )
            logger.info(f"Accounts response status: {response.status_code}")
            # Never the body (sec, T-08-24): it can carry provider detail.
            response.raise_for_status()
            data = response.json()
            return data.get("results", [])

    async def get_cards(self, access_token: str) -> list[dict[str, Any]]:
        """
        Fetch all cards from TrueLayer.

        Args:
            access_token: Valid TrueLayer access token

        Returns:
            List of card data (formatted to look like accounts)
        """
        async with httpx.AsyncClient(timeout=TRUELAYER_TIMEOUT) as client:
            logger.info(f"Fetching cards from {self.api_url}/data/v1/cards")
            response = await client.get(
                f"{self.api_url}/data/v1/cards",
                headers=_data_headers(access_token),
            )
            logger.info(f"Cards response status: {response.status_code}")
            # Never the body (sec, T-08-24): it can carry provider detail.
            response.raise_for_status()
            data = response.json()
            # Format cards to look like accounts for compatibility
            cards = data.get("results", [])
            formatted_cards = []
            for card in cards:
                # Map card_type to account_type
                card_type = card.get("card_type", "CREDIT")
                if card_type == "CREDIT":
                    account_type = "CREDIT_CARD"
                elif card_type == "DEBIT":
                    account_type = "TRANSACTION"  # Debit cards are like transaction accounts
                else:
                    account_type = "OTHER"

                formatted_cards.append({
                    "account_id": card["account_id"],
                    "display_name": card.get("display_name", "Unknown Card"),
                    "account_type": account_type,
                    "currency": card.get("currency", "GBP"),
                    "card_network": card.get("card_network"),  # AMEX, VISA, etc.
                    "partial_card_number": card.get("partial_card_number"),
                })
            return formatted_cards

    async def get_account_balance(
        self, access_token: str, account_id: str
    ) -> dict[str, Any]:
        """
        Fetch balance for a specific account or card.

        Args:
            access_token: Valid TrueLayer access token
            account_id: TrueLayer account/card ID

        Returns:
            Balance data
        """
        async with httpx.AsyncClient(timeout=TRUELAYER_TIMEOUT) as client:
            # Try account balance first
            try:
                response = await client.get(
                    f"{self.api_url}/data/v1/accounts/{account_id}/balance",
                    headers=_data_headers(access_token),
                )
                response.raise_for_status()
                data = response.json()
                return data.get("results", [{}])[0]
            except Exception as e:
                logger.info("Account balance failed (%s), trying card balance", type(e).__name__)
                # Try card balance as fallback
                response = await client.get(
                    f"{self.api_url}/data/v1/cards/{account_id}/balance",
                    headers=_data_headers(access_token),
                )
                response.raise_for_status()
                data = response.json()
                return data.get("results", [{}])[0]

    async def get_transactions(
        self,
        access_token: str,
        account_id: str,
        from_date: datetime | None = None,
        to_date: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """
        Fetch transactions for an account or card.

        Args:
            access_token: Valid TrueLayer access token
            account_id: TrueLayer account/card ID
            from_date: Start date for transactions (default: 90 days ago)
            to_date: End date for transactions (default: now)

        Returns:
            List of transaction data
        """
        if from_date is None:
            from_date = datetime.now(timezone.utc) - timedelta(days=90)
        if to_date is None:
            to_date = datetime.now(timezone.utc)

        params = {
            "from": from_date.strftime("%Y-%m-%d"),
            "to": to_date.strftime("%Y-%m-%d"),
        }

        async with httpx.AsyncClient(timeout=TRANSACTIONS_TIMEOUT) as client:
            # Try account transactions first
            try:
                response = await client.get(
                    f"{self.api_url}/data/v1/accounts/{account_id}/transactions",
                    headers=_data_headers(access_token),
                    params=params,
                )
                response.raise_for_status()
                data = response.json()
                return data.get("results", [])
            except Exception as e:
                logger.info("Account transactions failed (%s), trying card transactions", type(e).__name__)
                # Try card transactions as fallback
                response = await client.get(
                    f"{self.api_url}/data/v1/cards/{account_id}/transactions",
                    headers=_data_headers(access_token),
                    params=params,
                )
                response.raise_for_status()
                data = response.json()
                return data.get("results", [])

    async def sync_accounts(self, bank_connection: BankConnection, db: Session, skip_token_refresh: bool = False) -> list[Account]:
        """
        Sync accounts from TrueLayer to database.

        Args:
            bank_connection: BankConnection object with TrueLayer tokens
            db: Database session
            skip_token_refresh: If True, skip automatic token refresh (for initial historical sync)

        Returns:
            List of synced Account objects
        """
        if not bank_connection.access_token:
            raise ValueError("Bank connection has no access token")

        # Check if token is expired and refresh if needed
        # IMPORTANT: Skip refresh during initial historical data sync (SCA requirement)
        if not skip_token_refresh:
            await self._ensure_fresh_token(bank_connection, db)

        # Fetch accounts from TrueLayer (try both accounts and cards endpoints)
        tl_accounts = []

        # Try to fetch regular accounts
        try:
            tl_accounts = await self.get_accounts(bank_connection.access_token)
            logger.info(f"Fetched {len(tl_accounts)} accounts")
        except Exception as e:
            _log_list_failure("accounts", bank_connection, e)

        # Try to fetch cards (for AMEX, etc.)
        try:
            tl_cards = await self.get_cards(bank_connection.access_token)
            logger.info(f"Fetched {len(tl_cards)} cards")
            tl_accounts.extend(tl_cards)  # Add cards to the accounts list
        except Exception as e:
            _log_list_failure("cards", bank_connection, e)

        if not tl_accounts:
            raise ValueError("No accounts or cards found for this connection")

        synced_accounts = []
        for tl_account in tl_accounts:
            # Try to get balance (may not work for cards)
            balance_data = None
            try:
                balance_data = await self.get_account_balance(
                    bank_connection.access_token, tl_account["account_id"]
                )
            except Exception as e:
                logger.warning("Could not fetch a balance for connection %s: %s", bank_connection.id, _describe(e))

            # Check if account already exists. Scoped to this user: another
            # user's row can't be decrypted with (or re-encrypted under) this
            # session's key.
            account = (
                db.query(Account)
                .filter(
                    Account.external_id == tl_account["account_id"],
                    Account.user_id == bank_connection.user_id,
                )
                .first()
            )

            if account:
                # Update existing account
                account.display_name = tl_account.get("display_name", "Unknown")
                account.account_type = tl_account.get("account_type", "TRANSACTION")
                account.currency = tl_account.get("currency", "GBP")
                # Fail safe (sec, T-08-24): a balance the bank didn't give
                # keeps the last one and stays stale; never zeroed or dropped,
                # which would understate a card's debt.
                if balance_data is not None:
                    account.current_balance = balance_data.get("current")
                    account.available_balance = balance_data.get("available")
                    account.balance_updated_at = datetime.now(timezone.utc)
            else:
                # Create new account
                account = Account(
                    user_id=bank_connection.user_id,
                    bank_connection_id=bank_connection.id,
                    external_id=tl_account["account_id"],
                    provider_name=bank_connection.provider_name,
                    account_type=tl_account.get("account_type", "TRANSACTION"),
                    display_name=tl_account.get("display_name", "Unknown"),
                    currency=tl_account.get("currency", "GBP"),
                    current_balance=(balance_data or {}).get("current"),
                    available_balance=(balance_data or {}).get("available"),
                    balance_updated_at=datetime.now(timezone.utc) if balance_data is not None else None,
                )
                db.add(account)

            if balance_data is not None and account.account_type == "CREDIT_CARD":
                self._keep_card_statement(db, bank_connection, account, balance_data)
            synced_accounts.append(account)

        db.commit()
        return synced_accounts

    @staticmethod
    def _keep_card_statement(db: Session, bank_connection: BankConnection, account: Account, balance: dict) -> None:
        """Keep the statement the card balance response carries (T-10-2). A
        failure here never stops the sync, and logs the exception type only."""
        db.flush()  # a new card needs its id; outside the savepoint so it is kept
        stored = owes = False
        try:
            with db.begin_nested():
                stored = store_provider_statement(db, account, balance)
        except Exception as e:
            logger.warning("Could not keep a card statement: %s", type(e).__name__)
        # The coverage line must never fail a sync (sec on #187): a failure
        # working out a boolean reports it as False; the line still goes out.
        try:
            owes = statement_owes(account, balance)
        except Exception as e:
            logger.warning("Could not check the card statement's sign: %s", type(e).__name__)
        try:
            log_statement_field_coverage(bank_connection.provider_id, balance, owes, stored)
        except Exception as e:
            logger.warning("Could not log card statement coverage: %s", type(e).__name__)

    async def sync_transactions(
        self, bank_connection: BankConnection, db: Session, days: int = 90, skip_token_refresh: bool = False,
        report: dict | None = None, history: bool = False,
    ) -> int:
        """
        Sync transactions from TrueLayer to database.

        Args:
            bank_connection: BankConnection object with TrueLayer tokens
            db: Database session
            days: Number of days to fetch (default: 90)
            skip_token_refresh: If True, skip automatic token refresh (for initial historical sync)
            report: if given, gets "accounts_skipped": accounts whose
                transactions couldn't be fetched (T-08-24), and "days":
                the window actually asked for
            history: the first sync after connecting (T-08-28). Banks give
                more than 90 days only in the first minutes after consent, so
                only then is a longer window asked for (falling back after a
                403). Every other sync asks for the last FALLBACK_DAYS of the
                London date straight away: asking for more only earns a 403
                and a second call per account, spending the bank's quota.

        Each account is fetched on its own: one that fails is skipped and the
        rest still sync. Raises TrueLayerError only if every account failed.

        Returns:
            Number of new transactions synced
        """
        if not bank_connection.access_token:
            raise ValueError("Bank connection has no access token")

        # IMPORTANT: Skip refresh during initial historical data sync (SCA requirement)
        if not skip_token_refresh:
            await self._ensure_fresh_token(bank_connection, db)

        # Get all accounts for this bank connection
        accounts = db.query(Account).filter(Account.bank_connection_id == bank_connection.id).all()

        if not accounts:
            logger.warning(f"No accounts found for bank connection {bank_connection.id}")
            return 0

        if history or days <= FALLBACK_DAYS:
            from_date = _utcnow() - timedelta(days=days)
        else:
            days, from_date = FALLBACK_DAYS, _fallback_from()
        to_date = datetime.now(timezone.utc)
        new_count = 0
        rules_error: Exception | None = None

        logger.info(f"Syncing transactions from {from_date.date()} to {to_date.date()} ({days} days)")

        skipped = 0
        failures: list[Exception] = []
        for account in accounts:
            # One account's endpoint failing (Monzo cards 403, Revolut cards
            # 501, a timeout) must not stop the others (T-08-24).
            try:
                tl_transactions = await self._account_transactions(bank_connection, account, days, from_date)
            except Exception as e:
                skipped += 1
                _log_skip(e, account)
                if not _not_offered(e):
                    failures.append(e)
                continue

            new = _unseen_transactions(db, account.id, tl_transactions)
            if new:
                # User-defined rules beat TrueLayer's generic categories. They
                # run before the rows are saved: a commit expires them, and
                # each would be read back on its own.
                before = [(tx.category, tx.counts_as_override) for tx in new]
                try:
                    with db.begin_nested():  # a failed query must not abort the save below
                        categorization.apply_rules(db, bank_connection.user_id, new)
                except Exception as e:
                    # The rows are saved without them; raised after the last account.
                    rules_error = rules_error or e
                    for tx, (category, counts_as) in zip(new, before):
                        tx.category, tx.counts_as_override = category, counts_as
                db.add_all(new)
                new_count += len(new)
            # Committed per account (sec, T-08-24): a later account's failure
            # can't roll back one that synced.
            db.commit()

        if rules_error:
            raise rules_error

        # Every account failed: the connection failed. An account the bank
        # doesn't offer transactions for (501, Revolut) isn't a failure, so a
        # bank that offers none still syncs (T-08-27).
        if skipped == len(accounts) and failures:
            db.rollback()
            first = failures[0]
            if isinstance(first, httpx.HTTPStatusError):
                status, code = first.response.status_code, _status_and_code(first).partition(" ")[2] or None
            else:
                status, code = None, type(first).__name__
            raise TrueLayerError("transactions failed for every account", status=status, code=code)
        bank_connection.last_synced_at = datetime.now(timezone.utc)
        db.commit()
        logger.info(f"Synced {new_count} new transactions for bank connection {bank_connection.id}")
        if report is not None:
            report["accounts_skipped"] = skipped
            report["days"] = days
        return new_count

    async def _account_transactions(self, bank_connection: BankConnection, account, days: int, from_date) -> list:
        """One account's transactions. The requested window first; only after
        a 403 (Monzo's "outside the last 90 days"), FALLBACK_DAYS from the
        London date (T-08-24). Any other failure isn't retried: a shorter
        window can't fix it, and each try spends the bank's quota (sec)."""
        token, ext = bank_connection.access_token, account.external_id
        if days <= FALLBACK_DAYS:
            return await self.get_transactions(token, ext, from_date=from_date)
        try:
            return await self.get_transactions(token, ext, from_date=from_date)
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 403:
                raise
            logger.warning("Failed to fetch %s days (%s), trying %s", days, _status_and_code(e), FALLBACK_DAYS)
        return await self.get_transactions(token, ext, from_date=_fallback_from())


# Singleton instance
truelayer_service = TrueLayerService()
