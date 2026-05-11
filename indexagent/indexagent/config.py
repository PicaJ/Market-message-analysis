"""
配置管理
"""

import os
from pathlib import Path
from dataclasses import dataclass, field


def _default_data_dir() -> Path:
    base = Path(os.environ.get("TRADING_DATA_DIR", "~/github_tradingpro/trading/data"))
    return base.expanduser()


@dataclass
class IndexConfig:
    # 路径
    data_dir: Path = field(default_factory=_default_data_dir)

    # SQLite
    db_path: str = ""
    journal_mode: str = "WAL"

    # FAISS
    index_dir: str = ""
    vector_dim: int = 512
    nlist: int = 100          # IVF 聚类数（数据量大时启用）
    use_ivf: bool = False     # 数据 <10万条用 Flat 索引即可

    # Embedding
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_device: str = "cpu"
    batch_size: int = 64
    hf_endpoint: str = ""  # HuggingFace 镜像，如 https://hf-mirror.com

    # FTS5
    fts_tokenizer: str = "unicode61"  # 中文可用 jieba 分词后入库

    # 查询
    default_top_k: int = 20
    hybrid_alpha: float = 0.7  # 向量检索权重 (1-alpha 为关键词权重)

    # Watch 模式
    watch_dir: str = ""        # 监控目录，留空则自动使用 data_dir/raw
    watch_interval: int = 30   # 轮询间隔（秒）
    processing_dir: str = ""   # 处理中目录，留空则自动使用 watch_dir/processing

    def __post_init__(self):
        if not self.db_path:
            self.db_path = str(self.data_dir / "news.db")
        if not self.index_dir:
            self.index_dir = str(self.data_dir / "vectors")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        Path(self.index_dir).mkdir(parents=True, exist_ok=True)
        if not self.processing_dir:
            watch = Path(self.watch_dir) if self.watch_dir else self.data_dir / "raw"
            self.processing_dir = str(watch / "processing")
        Path(self.processing_dir).mkdir(parents=True, exist_ok=True)
        if self.hf_endpoint:
            os.environ["HF_ENDPOINT"] = self.hf_endpoint
        # 优先用本地缓存，避免代理/网络问题阻塞模型加载
        os.environ.setdefault("HF_HUB_OFFLINE", "1")


def load_config(yaml_path: str | None = None) -> IndexConfig:
    """从 YAML 加载配置，缺失字段用默认值"""
    config = IndexConfig()
    if yaml_path and Path(yaml_path).exists():
        import yaml
        with open(yaml_path) as f:
            d = yaml.safe_load(f) or {}
        for k, v in d.items():
            if hasattr(config, k):
                setattr(config, k, v)
    return config
