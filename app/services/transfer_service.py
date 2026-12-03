"""Transfers between a user's own accounts."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from flask_sqlalchemy.pagination import Pagination
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models import Account, Transfer

from .common import ServiceError, commit, get_owned_or_404
from .validation import CENT, clean_text, validate_amount, validate_date

DESCRIPTION_MAX = 255


@dataclass(frozen=True)
class TransferInput:
    from_account_id: int
    to_account_id: int
    amount: Decimal
    transfer_date: date
    description: str = ""


def _lock_accounts(user_id: int, account_ids: set[int]) -> dict[int, Account]:
    """Lock the user's accounts with these ids (SELECT ... FOR UPDATE), keyed by id.

    Rows are locked in id order so two transfers on the same pair can't
    deadlock. populate_existing re-reads each row under the lock; without it,
    an Account already loaded in this session would keep values such as
    is_archived from before the lock was taken.
    """
    rows = db.session.execute(
        select(Account)
        .where(Account.id.in_(sorted(account_ids)), Account.user_id == user_id)
        .order_by(Account.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars()
    return {account.id: account for account in rows}


def create_transfer(user_id: int, data: TransferInput) -> Transfer:
    """Create a transfer atomically.

    A transfer is ONE row (see the Transfer model), so both balances change
    together or not at all. The two account rows are locked first (in id
    order, which avoids deadlocks) so neither can be archived by a concurrent
    request between the checks below and the commit.
    """
    if data.from_account_id == data.to_account_id:
        raise ServiceError("Choose two different accounts for a transfer.")
    amount = validate_amount(data.amount, field="Transfer amount")
    when = validate_date(data.transfer_date, field="Date")
    description = clean_text(data.description, field="Description", max_len=DESCRIPTION_MAX)

    locked = _lock_accounts(user_id, {data.from_account_id, data.to_account_id})
    if len(locked) != 2:  # a missing id means "not yours" or "doesn't exist"
        db.session.rollback()
        raise ServiceError("Please choose valid accounts.")
    for account in locked.values():
        if account.is_archived:
            db.session.rollback()
            raise ServiceError(f"'{account.name}' is archived. Restore it first.")

    transfer = Transfer(
        user_id=user_id,
        from_account_id=data.from_account_id,
        to_account_id=data.to_account_id,
        amount=amount,
        transfer_date=when,
        description=description,
    )
    db.session.add(transfer)
    commit("creating a transfer")
    return transfer


def delete_transfer(user_id: int, transfer_id: int) -> None:
    """Delete a transfer unless either account is archived.

    Both accounts are locked first, as in create_transfer, so neither can be
    archived by a concurrent request between the check and the commit.
    """
    transfer = get_owned_or_404(Transfer, transfer_id, user_id)
    locked = _lock_accounts(user_id, {transfer.from_account_id, transfer.to_account_id})
    if any(account.is_archived for account in locked.values()):
        db.session.rollback()
        raise ServiceError("Restore the archived account before deleting this transfer.")
    db.session.delete(transfer)
    commit("deleting a transfer")


def list_transfers(user_id: int, *, page: int = 1, per_page: int = 15) -> Pagination:
    stmt = (
        select(Transfer)
        .where(Transfer.user_id == user_id)
        .options(joinedload(Transfer.from_account), joinedload(Transfer.to_account))
        .order_by(Transfer.transfer_date.desc(), Transfer.id.desc())
    )
    return db.paginate(stmt, page=max(page, 1), per_page=per_page, max_per_page=100, error_out=False)


@dataclass(frozen=True)
class TransferRoute:
    """All of a user's transfers from one account to another within some dates."""

    from_account: str
    to_account: str
    count: int
    total: Decimal


def transfer_totals(user_id: int, start: date, end: date) -> list[TransferRoute]:
    """Transfers dated `start` to `end` (inclusive), totalled per route, largest first.

    Read-only and scoped to `user_id`. Archived accounts are included, so a past
    year's figures never change when an account is archived later.
    """
    rows = db.session.execute(
        select(
            Transfer.from_account_id,
            Transfer.to_account_id,
            func.count(Transfer.id),
            func.sum(Transfer.amount),
        )
        .where(Transfer.user_id == user_id, Transfer.transfer_date >= start, Transfer.transfer_date <= end)
        .group_by(Transfer.from_account_id, Transfer.to_account_id)
    ).all()
    names = dict(
        db.session.execute(select(Account.id, Account.name).where(Account.user_id == user_id)).all()
    )
    routes = [
        TransferRoute(names[source], names[target], int(count), Decimal(total).quantize(CENT))
        for source, target, count, total in rows
    ]
    return sorted(routes, key=lambda r: (-r.total, r.from_account.casefold(), r.to_account.casefold()))
