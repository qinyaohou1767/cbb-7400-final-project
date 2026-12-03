"""FHIR JSON I/O preserving decimal precision without a float conversion."""

from decimal import Decimal
import json


def loads(source):
    def reject_constant(value):
        # Python accepts these JavaScript constants by default; JSON and FHIR do not.
        raise json.JSONDecodeError(f"Non-finite number {value} is not valid JSON", value, 0)

    return json.loads(source, parse_float=Decimal, parse_constant=reject_constant)


def dumps(value):
    """Serialize JSON using the original Decimal exponent and significant digits."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("FHIR JSON decimals must be finite.")
        return str(value)
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(key, ensure_ascii=False) + ":" + dumps(item)
                              for key, item in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(dumps(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)
