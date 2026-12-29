"""Provider usage normalized to the Gateway's four disjoint token counters."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext


def _count(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError("Invalid usage counter")
    return value


def normalize(protocol, usage):
    if protocol == "openai":
        total = _count(usage["prompt_tokens"])
        output = _count(usage["completion_tokens"])
        details = usage.get("prompt_tokens_details") or {}
        read = _count(details.get("cached_tokens", 0))
        if read > total or ("total_tokens" in usage and _count(usage["total_tokens"]) != total + output):
            raise ValueError("Inconsistent prompt usage")
        if usage.get("cache_creation_input_tokens") or usage.get("cache_read_input_tokens"):
            raise ValueError("Ambiguous cache format")
        return dict(input=total - read, output=output, cache_read=read, cache_write=0)
    if protocol != "anthropic":
        raise ValueError("Unknown usage format")
    return dict(input=_count(usage["input_tokens"]), output=_count(usage["output_tokens"]),
                cache_read=_count(usage.get("cache_read_input_tokens", 0)),
                cache_write=_count(usage.get("cache_creation_input_tokens", 0)))


def _rate(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise ValueError("Missing price")
    try:
        value = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Invalid rate") from None
    if not value.is_finite() or not 0 <= value <= 10**12 or value.as_tuple().exponent < -12:
        raise ValueError("Unsupported rate")
    return value


class Price:
    """Freeze an explicitly resolved price entry for a single model and upstream."""

    def __init__(self, entry, unit):
        if unit not in ("CNY", "credits") or not entry:
            raise ValueError("Explicit pricing and currency required")
        self.unit = unit
        self.fixed = entry.get("price_type") == "per_call"
        if self.fixed:
            self.rates = {"price_per_call": _rate(entry.get("price_per_call"))}
        elif entry.get("price_type", "token") in ("token", "per_token"):
            self.rates = {k: _rate(entry.get(k)) for k in ("input", "output", "cache_read", "cache_write")}
        else:
            raise ValueError("Unsupported price type")

    @classmethod
    def from_gateway(cls, costs, *, upstream, model, unit, token_label=""):
        """Resolve the existing manual/group/auto priority. Never infer the currency."""
        entry, source = costs.resolve_price(upstream, model, token_label)
        if source == costs.SOURCE_DEFAULT:
            raise ValueError("Unpriced upstream")
        return cls(entry, unit)

    def micros(self, counts):
        # Per-million rates times tokens already yield millionths of the unit.
        with localcontext() as ctx:
            ctx.prec = 50
            if self.fixed:
                value = self.rates["price_per_call"] * 1_000_000
            else:
                value = sum(_count(counts[k]) * rate for k, rate in self.rates.items())
            return _count(int(value.to_integral_value(rounding=ROUND_HALF_UP)))
