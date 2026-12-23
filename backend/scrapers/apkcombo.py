"""APKCombo Chromium 搜索与详情核验。"""

from __future__ import annotations
import re as _re
from html import unescape
from backend.core.combo import render, parse_detail
from backend.core.catalog import (
    cached_link,
    exact_link,
    PACKAGE,
    detail_link,
    package_from_url,
)
from backend.models.schemas import ApkInfo
from backend.scrapers.base import BaseScraper


class ApkcomboScraper(BaseScraper):
    name = "APKCombo"

    async def fetch(self, package):
        from backend.core import bridge, storefront
        if bridge.paired.exists():
            return await storefront.search(self.name,package)
        if not PACKAGE.fullmatch(package):
            return ApkInfo(self.name, package, error="包名格式错误")
        cached = cached_link("combo", package)
        candidates = [cached] if cached else []
        candidates.append(f"https://apkcombo.com/zh/search/{package}")
        error = "APKCombo 搜索没有匹配完整包名的详情链接"
        for url in candidates:
            try:
                search = url != cached
                final, html = await render(url, "search" if search else "detail")
                if search and package_from_url(detail_link(final, "combo")) != package:
                    target = exact_link(html, "combo", package)
                    if not target:
                        continue
                    final, html = await render(target, "detail")
                version, code, name = parse_detail(final, html, package)
                if version:
                    return ApkInfo(
                        self.name,
                        package,
                        version=version,
                        version_code=code,
                        detail_url=detail_link(final, "combo"),
                        app_name=name or self._extract_app_name(html),
                        whats_new=self._extract_whats_new(html),
                    )
                error = "已匹配包名，但详情页未提供可确认版本"
            except (ConnectionError, PermissionError, TimeoutError) as exc:
                return ApkInfo(self.name, package, error=str(exc))
            except (ValueError, RuntimeError) as exc:
                error = str(exc)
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
