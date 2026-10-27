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


def mark_preview_sheets(workbook, sheet_names, signal_count):
    """Apply the final notice after line-specific titles can no longer overwrite it."""
    result = f'预览候选 {signal_count} 笔' if signal_count else '预览空仓（0 笔候选）'
    for name in sheet_names:
        sheet = workbook[name]
        sheet['A1'] = '【预览】' + str(sheet['A1'].value or '')
        sheet['A5'] = (
            f'⚠️ {result}；缺 kpl_list，仅供观察。待完整口径复核后重建，'
            '不执行、不登记正式交易。')
