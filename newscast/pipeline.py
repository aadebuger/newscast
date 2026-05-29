"""串起 fetch -> rewrite -> tts -> channels.json（滚动窗口）。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Channel, Config
from .fetch import fetch_new_items, load_state, save_state
from .rewrite import rewrite_segment
from .tts import synthesize_segment


def _load_manifest(cfg: Config) -> dict:
    if cfg.manifest_path.exists():
        return json.loads(cfg.manifest_path.read_text("utf-8"))
    return {"channels": {}, "updated_at": None}


def _save_manifest(cfg: Config, manifest: dict) -> None:
    cfg.manifest_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8"
    )


def run_channel(channel: Channel, cfg: Config, state: dict, manifest: dict, tz: ZoneInfo) -> bool:
    """处理一个频道。生成了新片段返回 True。"""
    now = datetime.now(tz)
    items = fetch_new_items(channel, cfg, state, cfg.items_per_segment)
    if not items:
        print(f"[{channel.id}] 没有新内容，跳过")
        return False

    print(f"[{channel.id}] {len(items)} 条新内容，改写中…")
    clock = now.strftime("%H:%M")
    lines = rewrite_segment(channel, items, cfg, clock)

    state["seq"] = state.get("seq", 0) + 1
    seq = state["seq"]
    stamp = now.strftime("%Y%m%dT%H%M")
    seg_id = f"{channel.id}-{stamp}"
    rel = f"{channel.id}/{seg_id}.mp3"
    out_path = cfg.audio_dir / rel

    print(f"[{channel.id}] 合成语音 {len(lines)} 行 -> {rel}")
    duration = synthesize_segment(lines, channel, cfg, out_path)

    segment = {
        "id": seg_id,
        "seq": seq,
        "title": f"{channel.name}频道 · {clock} 简报",
        "audio_url": f"{cfg.public_base_url}/{rel}",
        "duration": duration,
        "published": now.isoformat(),
        "items": [
            {"headline": it.headline, "source": it.source, "url": it.url} for it in items
        ],
    }

    ch = manifest["channels"].setdefault(
        channel.id, {"id": channel.id, "name": channel.name, "segments": []}
    )
    ch["name"] = channel.name
    ch["segments"].append(segment)
    ch["segments"] = ch["segments"][-cfg.keep_segments :]  # 滚动窗口
    ch["updated_at"] = now.isoformat()
    print(f"[{channel.id}] 完成，{duration}s")
    return True


def run_once(cfg: Config) -> None:
    tz = ZoneInfo(cfg.timezone)
    state = load_state(cfg)
    manifest = _load_manifest(cfg)
    changed = False
    for channel in cfg.channels:
        try:
            if run_channel(channel, cfg, state, manifest, tz):
                changed = True
        except Exception as e:  # noqa: BLE001
            print(f"[{channel.id}] [error] {e}")
    if changed:
        manifest["updated_at"] = datetime.now(tz).isoformat()
        _save_manifest(cfg, manifest)
    save_state(cfg, state)
    print(f"清单已更新 -> {cfg.manifest_path}")
