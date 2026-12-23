"""Google Play 爬虫 — google-play-scraper + Playwright 降级.

复用 gvc/sources.py:check_google() 的核心逻辑.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

from backend.config import get_settings
from backend.logging_setup import get_logger
from backend.models.schemas import ApkInfo
from backend.scrapers.base import BaseScraper

logger = get_logger()


class GooglePlayScraper(BaseScraper):
    name = "Google Play"

    async def fetch(self, package: str) -> ApkInfo:
        """Google Play 双语言查询: 中文站取标题, 英文站取更新内容.

        中文 Google Play (lang=zh, country=cn) 的 recentChanges 常为空,
        英文站 (lang=en, country=us) 几乎总有完整 changelog。

        v2.8.1: 修复 Cookie 传递问题 + 库异常时降级到 HTTP 解析.
        """
        try:
            cookie_data = self._load_cookies()

            # 并行请求中文站 + 英文站
            info_cn, info_en = await asyncio.gather(
                asyncio.to_thread(self._gp_fetch, package, cookie_data, "zh", "cn"),
                asyncio.to_thread(self._gp_fetch, package, cookie_data, "en", "us"),
                return_exceptions=True,
            )
            if isinstance(info_cn, Exception) and isinstance(info_en, Exception):
                raise info_en
            if isinstance(info_cn, Exception):
                info_cn = {}
            if isinstance(info_en, Exception):
                info_en = {}

            # 版本号优先中文站, 空则用英文站
            version_cn = info_cn.get("version") or ""
            version_en = info_en.get("version") or ""
            version = (
                version_cn
                if version_cn
                and version_cn.lower() not in ("varies with device", "varies")
                else version_en
            )

            # 提前提取 (错误路径也需要)
            title = info_cn.get("title", "") or info_en.get("title", "") or ""
            whats_new_early = (
                info_en.get("recentChanges") or info_cn.get("recentChanges") or ""
            )

            if not version or version.lower() in ("varies with device", "varies", ""):
                return ApkInfo(
                    source=self.name,
                    package=package,
                    error="Varies with device",
                    app_name=title or None,
                    english_title=info_en.get("title"),
                    whats_new=whats_new_early or None,
                )

            # 发布日期
            release_date = None
            updated_ts = info_cn.get("updated") or info_en.get("updated")
            if updated_ts:
                try:
                    release_date = datetime.fromtimestamp(int(updated_ts)).strftime(
                        "%Y-%m-%d"
                    )
                except (ValueError, OSError):
                    release_date = str(updated_ts)

            return ApkInfo(
                source=self.name,
                package=package,
                version=version,
                version_name=version,
                version_code=None,
                release_date=release_date,
                file_size=info_cn.get("size", "") or info_en.get("size", ""),
                detail_url=f"https://play.google.com/store/apps/details?id={package}&hl=zh_CN",
                abis=[],
                app_name=title or None,
                english_title=info_en.get("title"),
                whats_new=whats_new_early or None,
            )
        except ImportError:
            # v2.8.1: 库不可用时降级到 HTTP 解析 Google Play 页面
            return await self._fallback_http(package)
        except Exception as e:
            err_msg = f"{type(e).__name__}: {e!s}"[:100]
            if "404" in err_msg or "NotFoundError" in err_msg:
                err_msg = "App not found on Google Play"
            elif "URLError" in err_msg or "timeout" in err_msg.lower():
                err_msg = "Google Play unreachable (proxy needed)"
            return ApkInfo(source=self.name, package=package, error=err_msg)

    def _gp_fetch(
        self,
        package: str,
        cookie_data: dict | None,
        lang: str = "en",
        country: str = "us",
    ):
        from google_play_scraper.features.app import Formats, parse_dom
        from backend.core.network import proxy_for
        from curl_cffi import requests

        url = Formats.Detail.build(app_id=package, lang=lang, country=country)
        for attempt in range(2):
            resp = requests.get(
                url,
                proxy=proxy_for(url),
                cookies=cookie_data if isinstance(cookie_data, dict) else None,
                timeout=max(5, get_settings().request_timeout),
                allow_redirects=False,
            )
            if resp.status_code == 404 and not attempt:
                url = Formats.Detail.fallback_build(app_id=package, lang=lang)
                continue
            if resp.status_code != 200:
                raise RuntimeError(f"Google Play HTTP {resp.status_code}")
            return parse_dom(dom=resp.text, app_id=package, url=url)

    async def _fallback_http(self, package: str) -> ApkInfo:
        """v2.8.1: google-play-scraper 不可用时的 HTTP 降级.

        直接请求 Google Play 页面, 用通用解析器提取版本.
        """
        try:
            from backend.core.http_client import http_get
            from backend.core.parser import extract_both

            url = f"https://play.google.com/store/apps/details?id={package}&hl=zh_CN"
            status, html = await http_get(url)
            if status == 200 and len(html) > 500:
                version, vcode = extract_both(html, package)
                if version:
                    return ApkInfo(
                        source=self.name,
                        package=package,
                        version=version,
                        version_code=vcode,
                        detail_url=url,
                    )
            return ApkInfo(
                source=self.name,
                package=package,
                error=f"Google Play unreachable (HTTP {status})",
            )
        except Exception as e:
            return ApkInfo(
                source=self.name,
                package=package,
                error=f"Fallback failed: {type(e).__name__}",
            )

    def _load_cookies(self) -> dict | None:
        """从配置中的 cookie 文件加载."""
        settings = get_settings()
        path = settings.google_play_cookie_path
        if not path:
            return None
        cookie_file = Path(path)
        if not cookie_file.exists():
            logger.warning("Google Play Cookie 文件不存在: {}", path)
            return None
        try:
            with open(cookie_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning("加载 Google Play Cookie 失败: {}", e)
            return None
