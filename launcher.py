"""游戏包名爬虫系统 v4.5.2 — 桌面启动器 (快速启动/关闭).

双击运行: 启动后端服务 → 打开浏览器 → 等待退出 → 清理.
"""

from __future__ import annotations

import ctypes
import os
import signal
import sys
import time
import threading
import webbrowser
import shutil
from pathlib import Path


def get_app_dir() -> Path:
    """获取持久数据目录 (EXE 所在目录或开发目录)."""
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent  # EXE 所在目录, 数据持久化
    return Path(__file__).parent


def get_bundle_dir() -> Path:
    """获取 PyInstaller 打包资源目录 (chromium, 预置 config.json)."""
    if getattr(sys, 'frozen', False):
        return Path(sys._MEIPASS)  # 临时解压目录, 仅用于只读资源
    return Path(__file__).parent


# ── 强制退出 (v3.0: 直接 os._exit, 不等待任何清理) ────

def _force_exit():
    """收到关闭信号时立即强制退出进程."""
    try:
        print("\n[v3.0] 收到关闭信号，强制退出...")
    except Exception:
        pass
    os._exit(0)


def _setup_exit_handler():
    """注册控制台关闭事件 + Unix 信号."""
    if sys.platform == "win32":
        @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
        def _handler(ctrl_type):
            if ctrl_type == 2:  # CTRL_CLOSE_EVENT
                _force_exit()
                return True
            if ctrl_type in (0, 1):  # CTRL_C_EVENT, CTRL_BREAK_EVENT
                _force_exit()
                return True
            return False
        ctypes.windll.kernel32.SetConsoleCtrlHandler(_handler, True)
    else:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda s, f: _force_exit())


def main():
    import uvicorn

    # 切换工作目录 (EXE 所在目录, 数据持久化)
    app_dir = get_app_dir()
    try:
        os.chdir(app_dir)
    except OSError as e:
        print(f"[错误] 无法切换工作目录: {app_dir} — {e}")
        sys.exit(1)

    # EXE 模式: 首次运行复制预置 config.json + Chromium, 设置持久路径
    if getattr(sys, 'frozen', False):
        bundle_dir = get_bundle_dir()
        chromium_dir = bundle_dir / "chromium"
        if chromium_dir.exists():
            # v3.3: 复制 Chromium 到持久目录, 避免从 Temp 目录运行被杀软拦截
            local_chromium = app_dir / "chromium"
            if not local_chromium.exists():
                try:
                    print("[启动] 首次运行, 复制 Chromium 到持久目录...")
                    shutil.copytree(chromium_dir, local_chromium)
                    print(f"[启动] Chromium 已复制: {local_chromium}")
                except OSError as e:
                    print(f"[警告] 复制 Chromium 失败: {e}, 将使用临时目录")

        # 复制预置 config.json (如果目标位置不存在)
        bundle_config = bundle_dir / "config.json"
        local_config = app_dir / "config.json"
        if not local_config.exists() and bundle_config.exists():
            try:
                shutil.copy(bundle_config, local_config)
            except OSError as e:
                print(f"[警告] 复制 config.json 失败: {e}, 将使用默认配置")

    # 确保数据目录
    for subdir in ("data", "downloads", "logs"):
        try:
            Path(f"./{subdir}").mkdir(parents=True, exist_ok=True)
        except OSError as e:
            print(f"[警告] 创建目录 ./{subdir} 失败: {e}")

    # v3.8: 清理残留浏览器锁文件 (上次 os._exit 硬杀后 Chromium 遗留)
    singleton_lock = Path("./data/browser_profile/SingletonLock")
    if singleton_lock.exists():
        try:
            singleton_lock.unlink()
            print("[启动] 已清理残留浏览器锁文件")
        except OSError as e:
            print(f"[警告] 清理浏览器锁文件失败: {e}")

    host = "127.0.0.1"
    port = 8000

    # v3.5: 避免关闭其他程序
    import socket as _socket
    _sock = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    _in_use = _sock.connect_ex((host, port)) == 0
    _sock.close()
    if _in_use:
        raise RuntimeError("端口 8000 已被占用，请先关闭旧版或检查占用程序。")

    # v3.6: 等待端口可访问后再打开浏览器 (避免低配电脑 ERR_CONNECTION_REFUSED)
    def wait_for_port(h: str, p: int, timeout: float = 30.0) -> bool:
        # 先等 uvicorn 完成模块导入和端口绑定 (低配电脑需要更长时间)
        time.sleep(3.0)
        start = time.time()
        while time.time() - start < timeout:
            try:
                sock = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
                sock.settimeout(0.5)
                if sock.connect_ex((h, p)) == 0:
                    sock.close()
                    return True
                sock.close()
            except Exception:
                pass
            time.sleep(0.3)
        return False

    def open_browser():
        if wait_for_port(host, port):
            webbrowser.open(f"http://{host}:{port}")
            print(f"[启动] 浏览器已打开: http://{host}:{port}")
        else:
            print(f"[警告] 后端端口未能及时监听，请手动打开浏览器访问 http://{host}:{port}")

    threading.Thread(target=open_browser, daemon=True).start()

    # v3.0: 注册强制退出处理器
    _setup_exit_handler()

    print(f"游戏包名爬虫系统 v4.5.2")
    print(f"启动服务: http://{host}:{port}")
    print(f"工作目录: {os.getcwd()}")
    print("-" * 50)

    try:
        uvicorn.run(
            "backend.main:app",
            host=host,
            port=port,
            log_level="info",
            access_log=False,
            timeout_graceful_shutdown=2,
        )
    except KeyboardInterrupt:
        print("\n用户中断, 正在退出...")
    except Exception as e:
        print(f"\n[服务异常] {e}")
        import traceback
        traceback.print_exc()
        print("\n按 Enter 键退出...")
        input()


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        from backend.main import app
        from backend.cron.update_tracker import _parse_apkcombo_html
        assert app.version == "4.5.2"
        from backend.artwork import decode
        from PIL import Image
        import io
        sample = io.BytesIO()
        Image.new("RGB", (256, 256)).save(sample, "WEBP")
        assert Image.open(io.BytesIO(decode(sample.getvalue()))).size == (144, 144)
        assert (get_bundle_dir() / "frontend/dist/index.html").is_file()
        assert _parse_apkcombo_html('<a href="/zh/demo/org.demo.game/">Demo</a>')[0]["package_name"] == "org.demo.game"
        from backend.news_feed import Renderer, GK
        from backend.core.http_client import get_chromium_executable
        from playwright.sync_api import sync_playwright
        executable=get_chromium_executable()
        if getattr(sys,"frozen",False):
            assert executable and Path(executable).resolve().is_relative_to(get_bundle_dir().resolve())
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=executable,timeout=30000)
            try:
                page=browser.new_page(service_workers="block")
                page.set_content('<main></main><script>document.querySelector("main").innerHTML=\'<a class="item" href="/1.html">Android Demo launches today</a>\'</script>')
                from backend.news_feed import extract
                assert len(extract(GK,page.content()))==1
                print("NEWS_RENDER_OK")
            finally:
                browser.close()
        if "--check-combo" in sys.argv:
            import asyncio
            from backend.core.browser_manager import get_browser_manager
            from backend.core.combo import render,parse_detail
            async def check_combo():
                manager=get_browser_manager()
                if not await manager.start():
                    raise RuntimeError("Bundled Chromium startup failed")
                try:
                    url="https://apkcombo.com/zh/category/game/latest-updates/"
                    try:
                        _,html=await render(url,"list")
                        rows=_parse_apkcombo_html(html)
                        print("COMBO_LIST",len(rows),"WITH_VERSION",sum(bool(r["version_name"]) for r in rows))
                        if rows:
                            row=rows[0]
                            final,detail=await render(row["detail_url"],"detail")
                            version,code,_=parse_detail(final,detail,row["package_name"])
                            print("COMBO_DETAIL",row["package_name"],version,code)
                    except (OSError,ValueError,RuntimeError) as exc:
                        print("COMBO_LIVE_UNAVAILABLE",ascii(str(exc))[:240])
                finally:
                    await manager.stop()
            asyncio.run(check_combo())
        print("SELFTEST_OK_4.5.2")
        sys.exit(0)
    try:
        main()
    except Exception as e:
        print(f"\n[致命错误] {e}")
        import traceback
        traceback.print_exc()
        print("\n按 Enter 键退出...")
        input()
