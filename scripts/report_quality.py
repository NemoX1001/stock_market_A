"""Shared data-quality warnings for daily report artifacts."""

from __future__ import annotations

from daily_four_sources import FOUR_SOURCES, source_published


def missing_daily_sources(engine, trade_date: str) -> list[str]:
    """Return unpublished daily source names in canonical order."""
    return [
        item["source"]
        for item in FOUR_SOURCES
        if not source_published(engine, item["source"], trade_date)
    ]


def source_gap_warning(missing_sources: list[str]) -> str:
    """Build one user-facing warning without representing missing data as zero."""
    if not missing_sources:
        return ""
    joined = ", ".join(missing_sources)
    return (
        f"四源缺失：{joined}。封板时间、题材、竞价及三线策略可能不完整，"
        "本报告禁止作为下单依据。"
    )
