"""Exchange-rate helpers: turn supplier costs (INR / GBP / EUR) into Indian rupees."""
from datetime import date

import pandas as pd

from syncora import config
from syncora.db import query_df


def latest_rates(business_date: date = config.BUSINESS_DATE) -> dict[str, float]:
    """Most recent INR rate per currency on or before the business date, e.g. {'GBP': 119.85, ...}.

    INR is always 1.0. A currency with no rate at all is simply missing from the
    dict - callers must handle that (pricing logs it as error PRC-001).
    """
    df = query_df(
        """
        SELECT currency, inr_per_unit
        FROM exchange_rates e
        WHERE rate_date = (SELECT MAX(rate_date) FROM exchange_rates x
                           WHERE x.currency = e.currency AND x.rate_date <= ?)
        """,
        (business_date.isoformat(),),
    )
    rates = dict(zip(df.currency, df.inr_per_unit))
    rates["INR"] = 1.0
    return rates


def cost_in_inr(business_date: date = config.BUSINESS_DATE) -> pd.Series:
    """Unit cost of every part in INR, indexed by part_id (NaN if the currency has no rate)."""
    parts = query_df("SELECT part_id, unit_cost, currency FROM parts").set_index("part_id")
    rates = latest_rates(business_date)
    return parts.unit_cost * parts.currency.map(rates)
