"""Compatibility wrapper for the gateway web search tool."""

from __future__ import annotations

from ..gateway.search import WebSearchTool

    @staticmethod
    def _looks_like_ddg_block_page(html_text: str) -> bool:
        low = (html_text or "").lower()
        needles = (
            "anomaly",
            "automated traffic",
            "unusual traffic",
            "verify you are human",
            "captcha",
        )
        return any(n in low for n in needles)
