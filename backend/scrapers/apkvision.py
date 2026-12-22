"""APKVision 单包查询。只采信包名与目标完全一致的详情页。"""

from bs4 import BeautifulSoup
from backend.core.catalog import (
    cached_link,
    listings,
    vision_package,
    metadata,
    PACKAGE,
)
from backend.core.http_client import http_get, is_cloudflare_block
from backend.core.parser import extract_both
from backend.models.schemas import ApkInfo
from backend.scrapers.base import BaseScraper


class ApkvisionScraper(BaseScraper):
    name = "APKVision"

    async def fetch(self, package):
        if not PACKAGE.fullmatch(package):
            return ApkInfo(self.name, package, error="包名格式错误")
        cached = cached_link("vision", package)
        seen = set()
        error = "没有找到包名完全一致的 APKVision 详情页"
        for search in [
            None,
            f"https://apkvision.org/?s={package}",
            f"https://apkvision.org/search?q={package}",
        ]:
            if search:
                status, html = await http_get(search)
                if status != 200 or is_cloudflare_block(html):
                    error = f"搜索请求未成功 HTTP {status}"
                    continue
                urls = [r["detail_url"] for r in listings(html, "vision")][:4]
            else:
                urls = [cached] if cached else []
            for url in urls:
                if url in seen:
                    continue
                seen.add(url)
                status, html = await http_get(url)
                if status != 200 or is_cloudflare_block(html):
                    continue
                soup = BeautifulSoup(html, "html.parser")
                if vision_package(soup) != package:
                    continue
                version, code = extract_both(html, package)
                version = metadata(soup).get("softwareVersion") or version
                return ApkInfo(
                    self.name,
                    package,
                    version=version,
                    version_code=code,
                    detail_url=url,
                    app_name=soup.h1.get_text(" ", strip=True) if soup.h1 else None,
                    error=None if version else "已核对包名，未找到版本",
                )
        return ApkInfo(self.name, package, error=error)
