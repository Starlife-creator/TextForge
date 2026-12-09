"""路径规范化与安全校验（铁律 4：os.path.normcase(Path.resolve()) 规范化比较）。"""
import os
from pathlib import Path
from urllib.parse import urlparse

class PathValidationError(ValueError):
    """输入路径/输出路径/URL 校验失败。"""

# 输入体积闸门（审计 H1）：phase0 会把全文读进内存拆章，无上限时数十 MB
# 级大书可把 sidecar 拖到 OOM 被系统杀掉。入口先按字节数拦截并给出可
# 操作的报错；确有更大书稿时可用环境变量调高（单位 MB，单文件与总量
# 共用 TEXTFORGE_MAX_INPUT_MB / TEXTFORGE_MAX_INPUT_TOTAL_MB）。
def _env_limit_mb(name: str, default: int) -> int:
    try:
        v = int(os.environ.get(name, "") or default)
        return v if v > 0 else default
    except ValueError:
        return default

MAX_INPUT_FILE_BYTES = _env_limit_mb("TEXTFORGE_MAX_INPUT_MB", 100) * 1024 * 1024
MAX_INPUT_TOTAL_BYTES = _env_limit_mb("TEXTFORGE_MAX_INPUT_TOTAL_MB", 200) * 1024 * 1024

def _check_input_sizes(files: list[Path]) -> None:
    total = 0
    for f in files:
        try:
            size = f.stat().st_size
        except OSError as e:
            raise PathValidationError(f"输入文件无法读取大小：{f}（{e}）")
        if size > MAX_INPUT_FILE_BYTES:
            raise PathValidationError(
                f"输入文件过大：{f.name} 为 {size / 1048576:.1f} MB，"
                f"超过单文件上限 {MAX_INPUT_FILE_BYTES // 1048576} MB。"
                "请先拆分稿件，或调高环境变量 TEXTFORGE_MAX_INPUT_MB 后重试")
        total += size
    if total > MAX_INPUT_TOTAL_BYTES:
        raise PathValidationError(
            f"输入文件总大小 {total / 1048576:.1f} MB 超过上限 "
            f"{MAX_INPUT_TOTAL_BYTES // 1048576} MB。"
            "请分批处理，或调高环境变量 TEXTFORGE_MAX_INPUT_TOTAL_MB 后重试")

def _norm(p: Path) -> str:
    return os.path.normcase(str(p.resolve()))

def validate_request_paths(req) -> tuple[Path, Path]:
    """校验 StartRequest 的输入/输出路径与 api_url。
    返回规范化后的 (input_path, output_path)。失败抛 PathValidationError。"""
    if not req.input_path or not req.output_path:
        raise PathValidationError("输入路径和输出路径均不能为空")

    input_path = Path(req.input_path).expanduser()
    output_path = Path(req.output_path).expanduser()

    # 输入存在性与类型
    if not input_path.exists():
        raise PathValidationError(f"输入路径不存在：{input_path}")
    if req.input_mode == "single_file":
        if not input_path.is_file():
            raise PathValidationError(f"单文件模式需要一个文件：{input_path}")
        ext = input_path.suffix[1:].lower()
        if ext not in ("txt", "md", "docx"):
            raise PathValidationError(f"不支持的输入文件类型：.{ext}（仅支持 txt/md/docx）")
        if ext != req.input_format:
            raise PathValidationError(
                f"输入格式选择({req.input_format})与文件扩展名(.{ext})不一致")
        _check_input_sizes([input_path])
    else:
        if not input_path.is_dir():
            raise PathValidationError(f"多文件模式需要一个文件夹：{input_path}")
        doc_files = [f for f in input_path.iterdir()
                     if f.is_file() and f.suffix[1:].lower() in ("txt", "md", "docx")]
        if not doc_files:
            raise PathValidationError("输入文件夹中没有 txt/md/docx 文档")
        _check_input_sizes(doc_files)

    # 输出目录：规范化比较，防止多文件模式输出写进输入目录造成递归污染
    # 多文件模式输入是目录；单文件模式以其所在目录作为比较基准
    input_base = input_path if req.input_mode == "multi_file" else input_path.parent
    norm_base = _norm(input_base)
    # R3 P3-09：先判后建——旧实现先 mkdir 再做规范化比较，被拒的
    # 请求也会在输入目录里留下一个空输出目录（恰是该校验要防的
    # 污染），且 /api/start 的 409 拒绝同样有建目录副作用。
    # resolve() 对不存在的路径同样可算，先完成全部比较再建。
    norm_output = _norm(output_path)

    if norm_output == norm_base:
        raise PathValidationError("输出目录不能与输入目录相同，避免覆盖原始稿件")
    if norm_output.startswith(norm_base + os.sep):
        raise PathValidationError("输出目录不能位于输入目录内部，避免下次运行时把成品当原稿扫描")

    # diagnose_json（可选）：必须落在输出目录之内。该值会被 pipeline 直接
    # mkdir + 写入 diagnose_XX.json，不做校验的话任意调用方都能往任意目录
    # （启动目录、系统目录……）写文件 —— 与 output.clear 同类风险。
    dj = getattr(req, "diagnose_json", None)
    if dj:
        try:
            dj_resolved = Path(dj).expanduser().resolve()
        except OSError as e:
            raise PathValidationError(f"诊断输出路径无法解析：{dj}（{e}）")
        norm_dj = os.path.normcase(str(dj_resolved))
        if norm_dj != norm_output and not norm_dj.startswith(norm_output + os.sep):
            raise PathValidationError("诊断输出目录必须位于输出目录之内")

    # 全部合法性判断通过后才真正创建输出目录（先判后建）
    try:
        output_path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise PathValidationError(f"输出目录无法创建：{output_path}（{e}）")

    # 输出目录可写探测
    probe = output_path / ".textforge_write_probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except OSError as e:
        raise PathValidationError(f"输出目录不可写：{output_path}（{e}）")

    # api_url 基本合法性
    parsed = urlparse(req.api_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise PathValidationError(f"api_url 不合法：{req.api_url}")

    if not req.model or not req.model.strip():
        raise PathValidationError("模型名不能为空")

    return input_path, output_path
