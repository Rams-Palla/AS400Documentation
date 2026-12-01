import os
from functools import lru_cache


@lru_cache
def meter():
    from opentelemetry import metrics
    return metrics.get_meter("valuemomentum.as400")


@lru_cache
def metric(name, kind, unit):
    return getattr(meter(), "create_" + kind)("as400." + name, unit=unit)


def record(name, value, attributes=None, unit="1", kind="histogram"):
    if not os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING") or value is None:
        return
    instrument = metric(name, kind, unit)
    if kind == "counter":
        instrument.add(value, attributes)
    else:
        instrument.record(value, attributes)
