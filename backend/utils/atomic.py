import tempfile, os, json, time
from pathlib import Path


def replace_with_retry(tmp: str, path: Path) -> None:
    """os.replace 的 Windows 容错版本。

    Windows 上杀软/资源管理器/另一个线程正打开目标文件时，os.replace 会抛
    PermissionError [WinError 5]，而不是 POSIX 上的原子替换。e2e 实测：控制端点把
    Story_Bible.md 的写丢进 worker 线程，同时 status 线程正在读它，无互斥即撞。

    只对 PermissionError 退避重试（20/40/80/160/320ms，总上界 ~620ms，远小于
    任何闸门超时）；FileNotFoundError/其他 OSError 直接上抛，不吞真问题。
    """
    delays = (0.02, 0.04, 0.08, 0.16, 0.32)
    last = None
    for i in range(len(delays) + 1):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as e:
            last = e
            if i < len(delays):
                time.sleep(delays[i])
            else:
                raise
    if last is not None:
        raise last


# 内部别名（旧调用点保留 _replace_with_retry 名称）
_replace_with_retry = replace_with_retry


def _fsync_dir(dir_path: Path) -> None:
    """best-effort 目录 fsync（R3 P3-12）：POSIX 上 rename 后目录项
    不 fsync 目录，掉电/系统崩溃后新文件可能消失或回到旧版——
    progress.json（续跑依据）与 port.json（外壳找后端）都在此列。
    Windows 无法以此方式打开目录、NTFS 语义不同，跳过。"""
    if os.name == "nt":
        return
    try:
        fd = os.open(str(dir_path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def atomic_write_json(path: Path, data: dict, *, pretty: bool = True, sync: bool = True):
    """原子写 JSON（临时文件 + os.replace）。

    `pretty` 只管排版、`sync` 只管是否 fsync——原先两者是绑在一起的（pretty=False
    顺带去掉 fsync），于是「想要小一点的文件」必须悄悄牺牲掉电语义，这个取舍没人
    在评审里看见过。分成两个参数后各自可独立选择。

    progress.json 可能因缝合锚点内嵌全文而达到数十 MB，此时 indent=2 会让字节数
    与写盘量都翻倍以上；这类机器状态文件走 pretty=False, sync=True。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.stem + "_", suffix=".tmp")
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            # 注意：indent=None 只是不缩进，json 仍用默认分隔符 ', ' / ': '，
            # 只省 5% 体积；要真正紧凑必须显式传 separators。
            if pretty:
                json.dump(data, f, ensure_ascii=False, indent=2)
            else:
                json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            if sync:
                os.fsync(f.fileno())
        _replace_with_retry(tmp, path)
        if sync:
            _fsync_dir(path.parent)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        raise

def atomic_write_text(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.stem + "_", suffix=".tmp")
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(tmp, path)
        _fsync_dir(path.parent)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
