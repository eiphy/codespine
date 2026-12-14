from domain.money import MoneyAmount
from reporting.ledger_money import LedgerMoney


def copy_money(val: MoneyAmount) -> LedgerMoney:
    return LedgerMoney(val.amount_minor, val.currency_code, val.precision_scale)
