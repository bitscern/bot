import argparse
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import webview


DEFAULT_URL = "http://127.0.0.1:8501"


def resolve_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates = [exe_dir.parent, exe_dir]
        for c in candidates:
            if (c / "start_all.ps1").exists() and (c / "app_frontend.py").exists():
                return c
        return exe_dir
    return Path(__file__).resolve().parent


BASE_DIR = resolve_base_dir()
LAUNCHER_LOG = BASE_DIR / "desktop_launcher.log"


def log_line(message: str) -> None:
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(LAUNCHER_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {message}\n")
    except Exception:
        pass


def is_port_open(host: str, port: int, timeout: float = 0.8) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def wait_port(host: str, port: int, timeout_sec: int = 45) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if is_port_open(host, port):
            return True
        time.sleep(1)
    return False


def start_services() -> subprocess.Popen:
    script = BASE_DIR / "start_all.ps1"
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
    ]
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NO_WINDOW
    out_log = BASE_DIR / "desktop_launcher_startall.out.log"
    err_log = BASE_DIR / "desktop_launcher_startall.err.log"
    log_line(f"start_services cwd={BASE_DIR} cmd={' '.join(cmd)}")
    return subprocess.Popen(
        cmd,
        cwd=str(BASE_DIR),
        stdout=open(out_log, "a", encoding="utf-8"),
        stderr=open(err_log, "a", encoding="utf-8"),
        creationflags=creationflags,
    )


def stop_services() -> None:
    script = BASE_DIR / "stop_all.ps1"
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
    ]
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NO_WINDOW
    subprocess.run(
        cmd,
        cwd=str(BASE_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        check=False,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Launch desktop window for local app.")
    parser.add_argument("--url", default=DEFAULT_URL, help="App URL, default http://127.0.0.1:8501")
    parser.add_argument("--title", default="Web3 AI Agent", help="Desktop window title")
    parser.add_argument("--width", type=int, default=1360, help="Window width")
    parser.add_argument("--height", type=int, default=920, help="Window height")
    parser.add_argument("--skip-start", action="store_true", help="Do not call start_all.ps1")
    parser.add_argument("--stop-on-exit", action="store_true", help="Call stop_all.ps1 after window closes")
    parser.add_argument("--wait-timeout", type=int, default=60, help="Port wait timeout in seconds")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    log_line(f"desktop_app start frozen={getattr(sys, 'frozen', False)} base_dir={BASE_DIR}")

    if not args.skip_start:
        start_services()

    if not wait_port("127.0.0.1", 8501, timeout_sec=args.wait_timeout):
        log_line("wait_port failed: 127.0.0.1:8501 not ready")
        print("Service not ready on 127.0.0.1:8501, please check logs.", file=sys.stderr)
        return 1

    window = webview.create_window(
        title=args.title,
        url=args.url,
        width=args.width,
        height=args.height,
        resizable=True,
        min_size=(1080, 720),
    )
    webview.start()
    log_line("webview closed")

    if args.stop_on_exit:
        stop_services()
        log_line("stop_services called due to --stop-on-exit")

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        log_line(f"fatal exception: {exc!r}")
        raise
