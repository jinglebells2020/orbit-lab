"""Common SCPI reply validation."""
from decimal import Decimal, InvalidOperation


class BenchError(Exception):
    pass


def number(reply: str) -> Decimal:
    try:
        if len(reply) > 64:
            raise InvalidOperation
        value = Decimal(reply)
        if value.is_finite() and abs(value) < Decimal("1e12"):
            return value
    except InvalidOperation:
        pass
    raise BenchError("The instrument returned an invalid measurement.")


def enabled(reply: str) -> bool:
    if reply.upper() in {"1", "ON"}:
        return True
    if reply.upper() in {"0", "OFF"}:
        return False
    raise BenchError("The instrument returned an unknown output state.")


