from datetime import date

from verselect.exceptions import InvalidApiVersionHeader


def fast_parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise InvalidApiVersionHeader("header_value should be in ISO 8601 format") from exc
