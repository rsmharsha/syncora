"""Small helpers shared by the Streamlit pages: status badges, flash messages and charts."""
import re

import altair as alt
import pandas as pd
import streamlit as st

from syncora import config

# ------------------------------------------------------------------ status badges
# Every state is shown as an icon + the word, never colour alone.
BADGES = {
    # jobs
    "SUCCESS": "🟢 SUCCESS", "WARNING": "🟠 WARNING", "FAILED": "🔴 FAILED", "RUNNING": "🔵 RUNNING",
    # log levels
    "INFO": "⚪ INFO", "WARN": "🟠 WARN", "ERROR": "🔴 ERROR",
    # stock-out risk
    "HIGH": "🔴 HIGH", "MEDIUM": "🟠 MEDIUM", "LOW": "🟢 LOW", "NO DEMAND": "⚪ NO DEMAND",
    # price status
    "OK": "🟢 OK",
    # SLA clocks
    "MET": "✅ MET", "MISSED": "❌ MISSED", "ON TRACK": "🟢 ON TRACK", "AT RISK": "🟠 AT RISK",
    "BREACHED": "🔴 BREACHED", "PAUSED": "⏸️ PAUSED", "N/A": "➖ N/A",
    # investigations
    "AWAITING_APPROVAL": "🟠 AWAITING APPROVAL", "RESOLVED": "🟢 RESOLVED", "ESCALATED": "🟣 ESCALATED",
    "REJECTED": "⚪ REJECTED", "VERIFY_FAILED": "🔴 VERIFY FAILED",
    # root cause types
    "CUSTOMER_DATA": "📄 CUSTOMER DATA", "PLATFORM_BUG": "🐞 PLATFORM BUG",
}
PRIORITY_BADGES = {"P1": "🔴 P1", "P2": "🟠 P2", "P3": "🔵 P3", "P4": "⚪ P4"}


def badge(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return BADGES.get(str(value), str(value))


def current_user() -> str:
    """The name typed in the sidebar - used to sign approvals and replies."""
    return (st.session_state.get("user") or "support.engineer").strip()


# ------------------------------------------------------------------ flash messages (survive st.rerun)

def flash(message: str, kind: str = "success") -> None:
    st.session_state.setdefault("_flash", []).append((kind, message))


def show_flash() -> None:
    for kind, message in st.session_state.pop("_flash", []):
        getattr(st, kind)(message)


def strip_html_comments(markdown: str) -> str:
    """Runbooks carry <!-- kb-tags --> comments for the indexer; hide them when displaying."""
    return re.sub(r"<!--.*?-->\n?", "", markdown, flags=re.DOTALL)


# ------------------------------------------------------------------ charts
# Categorical colours in a FIXED order (validated reference palette): a series keeps its
# colour on every page because the order comes from the entity list, not from the data.
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
DEALER_COLORS = dict(zip(config.DEALERS, SERIES))


def bar_chart(df: pd.DataFrame, x: str, y: str, x_title: str, y_title: str, height: int = 260) -> alt.Chart:
    """One series of bars: rounded data-end, hover tooltip."""
    return (alt.Chart(df)
            .mark_bar(color=SERIES[0], cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
            .encode(x=alt.X(f"{x}:N", title=x_title, axis=alt.Axis(labelAngle=0)),
                    y=alt.Y(f"{y}:Q", title=y_title),
                    tooltip=[alt.Tooltip(f"{x}:N", title=x_title), alt.Tooltip(f"{y}:Q", title=y_title, format=",")])
            .properties(height=height))


def line_chart(df: pd.DataFrame, x: str, y: str, series: str, order: list[str], colors: list[str],
               x_title: str, y_title: str, height: int = 280) -> alt.Chart:
    """Several series as 2px lines with point markers; legend always shown; hover tooltip."""
    present = [s for s in order if s in set(df[series])]
    color = alt.Color(f"{series}:N", title=None, sort=present,
                      scale=alt.Scale(domain=present, range=[colors[order.index(s)] for s in present]),
                      legend=alt.Legend(orient="top"))
    return (alt.Chart(df)
            .mark_line(strokeWidth=2, point=alt.OverlayMarkDef(size=64, filled=True))
            .encode(x=alt.X(f"{x}:N", title=x_title, axis=alt.Axis(labelAngle=0)),
                    y=alt.Y(f"{y}:Q", title=y_title, scale=alt.Scale(zero=False)),
                    color=color,
                    tooltip=[alt.Tooltip(f"{series}:N", title=series.replace("_", " ")),
                             alt.Tooltip(f"{x}:N", title=x_title), alt.Tooltip(f"{y}:Q", title=y_title, format=",")])
            .properties(height=height))
