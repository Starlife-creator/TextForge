import socket, sys, os, time

IS_DEBUG = os.environ.get("TEXTFORGE_DEBUG", "0") == "1"

if sys.version_info[:2] < (3, 12):
    print(f"ERROR: 需要 Python 3.12+，当前 {sys.version}", file=sys.stderr)
    sys.exit(1)

def _bind_socket(port: int = 0):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(('127.0.0.1', port))
    return sock

def _append_boot_log(port: int, text: str) -> None:
    """启动兜底日志：logging_setup 之前的崩溃（缺依赖/导入失败）也要留下证据。

    便携包是 GUI 程序，stderr 用户看不到；只写 backend.log 的话，如果 app.py
    导入阶段就崩了，用户只会看到「后端没起来」而没有任何可诊断信息。
    """
    try:
        from utils.appdir import ensure_data_dir
        log_dir = ensure_data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "backend-boot.log"
        if path.exists() and path.stat().st_size > 2 * 1024 * 1024:
            path.unlink()
        with open(path, "a", encoding="utf-8") as f:
            f.write(
                f"[{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}] "
                f"port={port} pid={os.getpid()} "
                f"version={os.environ.get('TEXTFORGE_VERSION', 'dev')} {text}\n"
            )
    except Exception:
        pass


def _existing_instance(port_file) -> dict | None:
    """R2-09：port.json 指向的旧实例还活着（端口可连）时返回其内容。

    原先第二个实例无条件 unlink+重写 port.json 抢占端口文件，而它
    没有 TEXTFORGE_TOKEN 环境变量，所有请求 401、整个应用变砖。
    探测方式用 TCP 连接而非 os.kill(pid, 0)——后者在 Windows 上
    会 TerminateProcess 误杀旧实例。
    """
    import json
    try:
        data = json.loads(port_file.read_text(encoding="utf-8"))
        old_port = int(data.get("port") or 0)
    except Exception:
        return None
    if not old_port:
        return None
    try:
        with socket.create_connection(("127.0.0.1", old_port), timeout=0.5):
            return data
    except OSError:
        return None


if __name__ == "__main__":
    dev_port = os.environ.get("TEXTFORGE_DEV_PORT")
    try:
        from utils.appdir import ensure_data_dir
        # 端口文件必须和 Rust 外壳读的是**同一个**路径，否则前端永远等不到端口。
        # 两边都经由 appdir 解析（便携包 = exe 旁 data/，否则 %APPDATA%）。
        PORT_FILE = ensure_data_dir() / "port.json"
        alive = _existing_instance(PORT_FILE)
        if alive is not None:
            _append_boot_log(int(alive.get("port") or 0),
                             f"another instance alive pid={alive.get('pid')}; exiting")
            sys.exit(0)
        if IS_DEBUG and dev_port:
            sock = _bind_socket(int(dev_port))
        else:
            sock = _bind_socket(0)
        port = sock.getsockname()[1]
        sock.listen(128)
        _append_boot_log(port, "booting")

        from utils.atomic import atomic_write_json
        if PORT_FILE.exists():
            PORT_FILE.unlink()
        atomic_write_json(PORT_FILE, {"port": port, "timestamp": time.time(), "pid": os.getpid()})

        from uvicorn import Config, Server
        from app import app
        config = Config(app, log_level="warning", access_log=False)
        server = Server(config)
        server.run(sockets=[sock])
    except Exception:
        import traceback
        _append_boot_log(locals().get("port", 0), "STARTUP FAILED\n" + traceback.format_exc())
        raise
