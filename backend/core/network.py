"""Per-request proxy selection. Never change process-wide environment variables."""

from urllib import request
from urllib.parse import urlsplit, unquote
from backend.config import get_settings


def select(url, configured=None):
    target = urlsplit(url)
    if target.hostname in ("localhost", "127.0.0.1", "::1"):
        return None, "本机直连"
    value = (get_settings().proxy if configured is None else configured).strip()
    if value:
        return value, "手动代理"
    # Explicitly read WinINET before environment proxies. The registry adapter
    # handles both ProxyServer=host:port and per-protocol entries.
    registry = getattr(request, "getproxies_registry", None)
    system = registry() if registry else {}
    if system:
        if getattr(request, "proxy_bypass_registry", request.proxy_bypass)(
            target.hostname
        ):
            return None, "系统例外"
        address = system.get(target.scheme)
        return address, "Windows 系统代理" if address else "直连"
    env = request.getproxies()
    address = env.get(target.scheme) or env.get("all")
    if address and not request.proxy_bypass(target.hostname):
        return address, "环境代理"
    return None, "直连"


def proxy_for(url):
    return select(url)[0]


def display(url, configured=None):
    proxy, kind = select(url, configured)
    if not proxy:
        return kind
    try:
        u = urlsplit(proxy)
        return f"{kind} · {u.hostname}:{u.port}" if u.hostname else kind
    except ValueError:
        return "代理格式错误"


def browser_proxy(url):
    value = proxy_for(url)
    if not value:
        return None
    u = urlsplit(value)
    result = {"server": u.scheme + "://" + u.netloc.rsplit("@", 1)[-1]}
    if u.username:
        result.update(username=unquote(u.username), password=unquote(u.password or ""))
    return result
