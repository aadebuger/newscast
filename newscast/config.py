"""加载 config.toml，密钥从环境变量补进来。"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Voice:
    name: str
    workflow: str                       # workflow_dir 下的 API 格式 JSON 文件名
    reference: str = ""                 # clone/ultimate: 参考音频路径
    prompt_text: str = ""               # ultimate: 参考音频的逐字文本
    voice_description: str = ""         # design: 自然语言音色描述
    seed: int | None = None             # 固定 seed；不填则按文本派生


@dataclass
class Channel:
    id: str
    name: str
    voice_en: str
    voice_zh: str
    type: str = "rss"           # "rss" 或 "hotlist"
    sources: list[str] = field(default_factory=list)   # rss: feed URL 列表
    boards: list[str] = field(default_factory=list)    # hotlist: 榜单名列表

    @property
    def is_hotlist(self) -> bool:
        return self.type == "hotlist"


@dataclass
class Config:
    raw: dict
    root: Path

    # llm
    llm_base_url: str
    llm_model: str
    llm_api_key: str
    llm_temperature: float
    items_per_segment: int

    # tts (ComfyUI / VoxCPM2)
    tts_server: str
    gap_seconds: float
    sample_rate: int
    audio_channels: int
    bitrate: str
    workflow_dir: Path

    # publish
    audio_dir: Path
    manifest_path: Path
    public_base_url: str
    keep_segments: int
    timezone: str

    # hotlist (DailyHotApi)
    hotlist_base: str = ""

    channels: list[Channel] = field(default_factory=list)
    voices: dict[str, Voice] = field(default_factory=dict)

    @property
    def cache_dir(self) -> Path:
        return self.root / "data" / "cache"

    @property
    def state_path(self) -> Path:
        return self.root / "data" / "state.json"


def load_config(path: str | Path = "config.toml") -> Config:
    path = Path(path).resolve()
    root = path.parent
    with open(path, "rb") as f:
        raw = tomllib.load(f)

    llm = raw.get("llm", {})
    tts = raw.get("tts", {})
    pub = raw.get("publish", {})
    hot = raw.get("hotlist", {})

    channels = [
        Channel(
            id=c["id"],
            name=c["name"],
            voice_en=c["voice_en"],
            voice_zh=c["voice_zh"],
            type=c.get("type", "rss"),
            sources=c.get("sources", []),
            boards=c.get("boards", []),
        )
        for c in raw.get("channels", [])
    ]

    voices: dict[str, Voice] = {}
    for name, v in tts.get("voices", {}).items():
        voices[name] = Voice(
            name=name,
            workflow=v["workflow"],
            reference=v.get("reference", ""),
            prompt_text=v.get("prompt_text", ""),
            voice_description=v.get("voice_description", ""),
            seed=v.get("seed"),
        )

    def abspath(p: str) -> Path:
        q = Path(p)
        return q if q.is_absolute() else (root / q)

    return Config(
        raw=raw,
        root=root,
        llm_base_url=llm["base_url"].rstrip("/"),
        llm_model=llm["model"],
        llm_api_key=os.environ.get("NEWSCAST_LLM_API_KEY", ""),
        llm_temperature=float(llm.get("temperature", 0.6)),
        items_per_segment=int(llm.get("items_per_segment", 6)),
        tts_server=tts.get("server", "127.0.0.1:8188"),
        gap_seconds=float(tts.get("gap_seconds", 0.45)),
        sample_rate=int(tts.get("sample_rate", 24000)),
        audio_channels=int(tts.get("channels", 1)),
        bitrate=tts.get("bitrate", "64k"),
        workflow_dir=abspath(tts.get("workflow_dir", "workflows")),
        audio_dir=abspath(pub["audio_dir"]),
        manifest_path=abspath(pub["manifest_path"]),
        public_base_url=pub["public_base_url"].rstrip("/"),
        keep_segments=int(pub.get("keep_segments", 30)),
        timezone=pub.get("timezone", "Asia/Shanghai"),
        hotlist_base=hot.get("base_url", "").rstrip("/"),
        channels=channels,
        voices=voices,
    )
