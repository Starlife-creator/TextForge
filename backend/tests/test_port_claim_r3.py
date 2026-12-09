"""R3 P3-19 回归：port.json 认领必须原子（O_EXCL）。

顺序双启由 R2-09 的 probe 处理；并发双启时两个进程都 probe
到无实例、各自覆盖写，后写者赢、前者成孤儿。现独占创建
认领，失败方按旧实例存活与否让路或清残留重试。
"""
import json

import main as boot


def _payload(port):
    return {"port": port, "timestamp": 0, "pid": 12345}


def test_first_claim_wins_and_writes_payload(tmp_path):
    pf = tmp_path / "port.json"
    assert boot._claim_port_file(pf, _payload(9999)) is True
    assert json.loads(pf.read_text(encoding="utf-8"))["port"] == 9999


def test_stale_claim_reclaimed_when_instance_dead(tmp_path):
    pf = tmp_path / "port.json"
    assert boot._claim_port_file(pf, _payload(1)) is True  # 端口 1 无监听
    assert boot._claim_port_file(pf, _payload(8888)) is True
    assert json.loads(pf.read_text(encoding="utf-8"))["port"] == 8888


def test_live_instance_blocks_second_claim(tmp_path):
    sock = boot._bind_socket(0)
    sock.listen(1)
    port = sock.getsockname()[1]
    pf = tmp_path / "port.json"
    try:
        assert boot._claim_port_file(pf, _payload(port)) is True
        assert boot._claim_port_file(pf, _payload(7777)) is False
        assert json.loads(pf.read_text(encoding="utf-8"))["port"] == port
    finally:
        sock.close()
