"""APKCombo 爬虫 — /api/app 302 重定向 → 详情页版本提取.

复用 gvc/sources.py:check_apkcombo() 的核心逻辑.
"""

from __future__ import annotations

import re as _re
from html import unescape

from backend.core.http_client import http_get, is_cloudflare_block
from backend.core.catalog import cached_link, exact_link, PACKAGE
from backend.core.parser import extract_both
from backend.logging_setup import get_logger
from backend.models.schemas import ApkInfo
from backend.scrapers.base import BaseScraper

logger = get_logger()


class ApkcomboScraper(BaseScraper):
    name = "APKCombo"

    async def fetch(self, package: str) -> ApkInfo:
        if not PACKAGE.fullmatch(package):
            return ApkInfo(self.name, package, error="包名格式错误")
        base = "https://apkcombo.com"
        cached = cached_link("combo", package)
        urls = [
            cached,
            f"{base}/api/app/{package}",
            f"{base}/zh/{package}",
            f"{base}/search?q={package}",
        ]
        error = "未找到匹配版本"
        for url in urls:
            if not url:
                continue
            status, html = await http_get(url)
            if status != 200 or is_cloudflare_block(html):
                if status in (403,429):
                    return ApkInfo(self.name, package, error=f"HTTP {status} 访问受限")
                error = f"请求失败 HTTP {status}" if status else html[:64]
                continue
            if "/search?" in url:
                url = exact_link(html, "combo", package)
                if not url:
                    continue
                status, html = await http_get(url)
                if status != 200 or is_cloudflare_block(html):
                    continue
            version, code = extract_both(html, package)
            if version:
                return ApkInfo(
                    self.name,
                    package,
                    version=version,
                    version_code=code,
                    detail_url=url if "/api/" not in url else f"{base}/zh/{package}",
                    app_name=self._extract_app_name(html),
                    whats_new=self._extract_whats_new(html),
                )
        return ApkInfo(self.name, package, error=error)

    def _extract_app_name(self, html: str) -> str | None:
        """从 APKCombo 详情页提取应用名."""
        for pattern in [
            r'<h1[^>]*itemprop="name"[^>]*>([^<]+)</h1>',
            r'<div[^>]*class="[^"]*app-title[^"]*"[^>]*>([^<]+)</div>',
            r"<title>([^<]+) APK [^-]",  # "PUBG MOBILE APK - Download"
        ]:
            m = _re.search(pattern, html, _re.IGNORECASE)
            if m:
                name = m.group(1).strip()
                # 清理 title 标签中的 "APK" 等后缀
                name = _re.sub(r"\s+APK\s*$", "", name, flags=_re.IGNORECASE)
                return name
        return None

    def _extract_whats_new(self, html: str) -> str | None:
        """从 APKCombo 详情页提取更新内容."""
        for pattern in [
            r'<(?:div|section)[^>]*data-role="whatsnew"[^>]*>(.*?)</(?:div|section)>',
            r'<(?:div|section)[^>]*class="[^"]*whats-new[^"]*"[^>]*>(.*?)</(?:div|section)>',
        ]:
            m = _re.search(pattern, html, _re.DOTALL | _re.IGNORECASE)
            if m and m.group(1).strip():
                return self._clean_html(m.group(1).strip())
        return None

    @staticmethod
    def _clean_html(text: str) -> str:
        """移除 HTML 标签并解码实体，保留纯文本."""
        text = _re.sub(r"<br\s*/?>", "\n", text, flags=_re.IGNORECASE)
        text = _re.sub(r"<li[^>]*>", "\n- ", text, flags=_re.IGNORECASE)
        text = _re.sub(r"<[^>]+>", "", text)
        text = _re.sub(r"\n{3,}", "\n\n", text)
        text = unescape(text)
        return text.strip()
