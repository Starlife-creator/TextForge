from pydantic import BaseModel, Field, field_validator
from typing import Literal, Optional, List, Dict, Union
from urllib.parse import urlparse


def _check_http_url(value: str, label: str) -> str:
    """URL 入口校验（R3 P3-10）：scheme 必须 http/https 且带 netloc，
    与顶层 api_url 的 paths 校验同口径。"""
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{label} 不合法：只允许 http/https 地址")
    return value

class Temperatures(BaseModel):
    # 审计 M6：温度必须有界，误填（如 99）应在入口 422 而不是靠下游
    # API 的含糊报错暴露。合法采样温度区间按主流端点取 [0, 2]。
    diagnose: float = Field(default=0.3, ge=0.0, le=2.0)
    blueprint: float = Field(default=0.5, ge=0.0, le=2.0)
    refactor: float = Field(default=0.8, ge=0.0, le=2.0)
    stitch: float = Field(default=0.6, ge=0.0, le=2.0)
    # R3 P2-09：去味工序此前温度写死 0.4、不受用户配置管辖；
    # 独立成字段，缺省 0.4 与旧写死值一致（缺省行为不变）。
    polish: float = Field(default=0.4, ge=0.0, le=2.0)

class StartRequest(BaseModel):
    input_mode: Literal["single_file", "multi_file"]
    input_path: str
    output_path: str
    input_format: Literal["docx", "txt", "md"]
    api_url: str
    api_key: str = ""
    model: str
    context_window: int = Field(ge=8000, le=10_000_000)
    # 审计 M6：author_style 全文进每阶段 prompt，无上限会放大每轮 token
    # 消耗；novel_name 只作标题/文件名片段。两者都在入口封顶。
    author_style: str = Field(
        default="出版级文学重构，文笔凝练，注重画面感", max_length=2000)
    novel_name: Optional[str] = Field(default=None, max_length=200)
    rich_text: bool = False
    ssl_verify: bool = True
    proxy: Optional[str] = None
    temperatures: Temperatures = Temperatures()
    # B1 限流参数：批次间串行间隔（秒），避免连续请求触发云端限流。
    # 上限 300s：不封顶的话一次手误（999999）会让流水线在批次之间「活着」地
    # 傻等 11 天，只有 15s 一次的心跳能证明它还活着。
    batch_interval_sec: float = Field(default=2.0, ge=0, le=300)
    # 有界并发：默认 1（串行）。云端可调高；本地小模型并发容易 OOM，不建议。
    max_concurrency: int = Field(default=1, ge=1, le=4)

    # ---- 优化方案增量字段（默认值 = 旧版行为，无字段即 full_rewrite + 门全关） ----
    # P1.1 重构模式：缺省 full_rewrite（= 原「全部重构」极端档，行为不变）
    refactor_mode: Literal["full_rewrite", "fidelity", "fix_gaps", "reskin"] = "full_rewrite"
    # P1 门开关：缺省全关（不改变旧行为）
    # 例外：stitch_minimal_change 默认开。它拒绝的是「整段重写交界处」，
    # 而拒绝后的降级路径与缝合失败完全一致（保留原文交界），所以不会产出更差正文。
    refactor_gates: Dict[str, bool] = Field(default_factory=lambda: {
        "lock_names": False, "lock_plot": False, "inject_forbidden": False,
        "require_chapter_accept": False, "skip_stitch_if_smooth": False,
        "qc_block_export": False, "auto_rewrite_bad_batch": True,
        "stitch_minimal_change": True,
        # P1-1 canon 自动抽取：每波一次 LLM 调用，失败不影响交付
        "canon_auto_extract": True,
    })
    # P0.2 可选的禁改清单（仅非 full_rewrite 注入）
    forbidden_canon: List[str] = Field(default_factory=list, max_length=5000)
    # P1.3 reskin 人名/设定映射表 {旧名: 新名}
    name_map: Dict[str, str] = Field(default_factory=dict, max_length=1000)
    # P1.5 fix_gaps 时勾选的断层清单（诊断输出的断层 id/描述）
    fix_list: List[str] = Field(default_factory=list, max_length=5000)
    # P1.4 诊断输出路径（可选，与 batch_XX.txt 并存）
    diagnose_json: Optional[str] = None
    # P1.6 左右对照：phase3 后按章生成「原文 | 重构后」Markdown 对照（默认关）
    compare_output: bool = False
    # #20 可选 EPUB 导出：成品目录额外产出 .epub（导航目录 + 粗斜体映射），默认关。
    export_epub: bool = False
    # P2-1 去 AI 味工序：off 关（默认）/ light / standard。开启后每批
    # 定稿前多一道「只改味不动剧情」处理，保真校验不过则保留原文。
    polish_level: Literal["off", "light", "standard"] = "off"
    # P1.7 章快照：重构初稿(drafts)与缝合终稿(final)按逻辑章快照到
    # 02_workspace/snapshots/（原文在 split 目录，不再重复存）（默认关）
    chapter_snapshots: bool = False
    # P0.3 可选拆书预览门：默认 False（phase0 后直接进 phase1，保持旧行为）
    review_split: bool = False
    # P0.5 拆章增强：
    #   ai_split：规则识别置信度低时，允许调用 LLM 从候选行里挑章节边界（默认开）。
    #     只有低置信才触发，正常小说零额外调用。
    #   chapter_markers：用户自定义的章节标题行（精确匹配），优先级最高，
    #     用于规则与 AI 都搞不定的「创新排版」——这是最终兜底手段。
    ai_split: bool = True
    chapter_markers: List[str] = Field(default_factory=list, max_length=10000)
    # P4.1 分阶段模型：值可为模型名 str，或 dict{model, api_url?, api_key?}（A2 多服务商）
    # 审计 M6：条数封顶 + 键名/取值结构校验，误填在入口 422。
    models: Dict[str, Union[str, Dict[str, str]]] = Field(default_factory=dict, max_length=16)

    @field_validator("models")
    @classmethod
    def _check_models(cls, v: Dict) -> Dict:
        allowed_inner = {"model", "api_url", "api_key"}
        for key, val in v.items():
            if not isinstance(key, str) or not key or len(key) > 64:
                raise ValueError(f"models 键名不合法：{key!r}（应为阶段名，≤64 字符）")
            if isinstance(val, str):
                if len(val) > 512:
                    raise ValueError(f"models[{key}] 模型名过长")
            elif isinstance(val, dict):
                bad = set(val) - allowed_inner
                if bad:
                    raise ValueError(f"models[{key}] 含未知字段：{sorted(bad)}")
                for ik, iv in val.items():
                    if not isinstance(iv, str) or len(iv) > 4096:
                        raise ValueError(f"models[{key}].{ik} 取值不合法")
                # R3 P3-10：分阶段 api_url 此前绕过顶层 URL 校验，
                # file:// 等地址能过模型校验、在 pick_endpoint 原样
                # 返回后于深处含糊爆出。入口同口径校验为 422。
                inner_url = val.get("api_url")
                if inner_url:
                    _check_http_url(inner_url, f"models[{key}].api_url")
        return v

    @field_validator("forbidden_canon", "fix_list", "chapter_markers")
    @classmethod
    def _check_list_item_lengths(cls, v: List[str]) -> List[str]:
        # R3 P3-17：M6 只封顶了条数，单条字符串长度未封顶——超长
        # 单条会被多处整份复制进 prompt/progress，放大内存与写盘。
        for item in v or []:
            if not isinstance(item, str) or len(item) > 2000:
                raise ValueError("列表单条须为字符串且 ≤2000 字")
        return v

    @field_validator("name_map")
    @classmethod
    def _check_name_map_lengths(cls, v: Dict[str, str]) -> Dict[str, str]:
        for k, val in (v or {}).items():
            if len(str(k)) > 500 or len(str(val)) > 500:
                raise ValueError("name_map 键与值均须 ≤500 字")
        return v

    @field_validator("api_key", "input_path", "output_path")
    @classmethod
    def _check_scalar_lengths(cls, v: str) -> str:
        if v is not None and len(v) > 4096:
            raise ValueError("字段过长（上限 4096 字）")
        return v

    @field_validator("proxy")
    @classmethod
    def _check_proxy(cls, v: Optional[str]) -> Optional[str]:
        # R3 P3-10：proxy 此前无任何格式校验直达 httpx，误填排查成本高
        if v:
            _check_http_url(v, "proxy")
        return v
