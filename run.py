"""Start the patrol server. Run from any working directory."""

import argparse
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser


def open_when_ready(url):
    for _ in range(180):
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    webbrowser.open(url)
                    return
        except OSError:
            time.sleep(1)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="天坑净眸本地巡护系统")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="")
    p.add_argument("--lan", action="store_true", help="监听 0.0.0.0，允许同一局域网内的手机访问")
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args()
    host = args.host or ("0.0.0.0" if args.lan else "127.0.0.1")
    loopback = host in ("127.0.0.1", "localhost", "::1")
    if not loopback and not os.getenv("KARST_ALLOWED_HOSTS"):
        os.environ["KARST_ALLOWED_HOSTS"] = "*"
    url = f"http://127.0.0.1:{args.port}/"
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    with socket.socket() as probe:
        probe.settimeout(0.4)
        if probe.connect_ex((probe_host, args.port)) == 0:
            sys.exit("端口被占用。请查看已运行窗口，或使用 python run.py --port 8766")
    with socket.socket() as sock:
        try:
            sock.bind((host, args.port))
        except OSError:
            sys.exit("端口被占用。请查看已运行窗口，或使用 python run.py --port 8766")
    from app.server import api

    print("天坑净眸  " + url + "   按 Ctrl+C 停止", flush=True)
    if not loopback:
        print(f"局域网监听 {host}:{args.port}。PWA 离线与相机请使用 HTTPS 反向代理；演示账号见登录页。", flush=True)
    if not args.no_browser:
        threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()
    import uvicorn

    uvicorn.run(api, host=host, port=args.port, access_log=False)