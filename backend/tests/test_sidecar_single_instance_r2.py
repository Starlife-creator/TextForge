"""R2-09：双开 sidecar 时第二个实例不得抢占 port.json。"""
import importlib.util
import json
import socket
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "tf_main", Path(__file__).resolve().parent.parent / "main.py")
tf_main = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tf_main)


def test_alive_instance_detected(tmp_path):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    pf = tmp_path / "port.json"
    pf.write_text(json.dumps({"port": port, "pid": 4242}), encoding="utf-8")
    try:
        assert tf_main._existing_instance(pf) == {"port": port, "pid": 4242}
    finally:
        srv.close()
    # 端口关闭后不再视为存活
    assert tf_main._existing_instance(pf) is None


def test_missing_or_broken_port_file(tmp_path):
    assert tf_main._existing_instance(tmp_path / "nope.json") is None
    pf = tmp_path / "port.json"
    pf.write_text("{broken", encoding="utf-8")
    assert tf_main._existing_instance(pf) is None
