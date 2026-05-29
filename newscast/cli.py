"""命令行入口。

  uv run newscast run                    跑一遍所有频道
  uv run newscast loop --interval 3600   每小时循环
  uv run newscast say "测试一句" --voice anchor_zh_a   合成单句并试听
  uv run newscast play tech              播放某频道最新一段
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from datetime import datetime
from zoneinfo import ZoneInfo

from .comfy import ComfyClient
from .config import load_config
from .fetch import fetch_new_items, load_state, save_state
from .pipeline import run_once
from .rewrite import rewrite_segment
from .tts import _synthesize_line


def _find_player() -> list[str] | None:
    """挑一个可用的命令行播放器。"""
    for name, cmd in (
        ("ffplay", ["ffplay", "-autoexit", "-nodisp", "-loglevel", "quiet"]),
        ("mpv", ["mpv", "--no-video"]),
        ("afplay", ["afplay"]),            # macOS
        ("aplay", ["aplay"]),              # Linux WAV
        ("paplay", ["paplay"]),            # PulseAudio
    ):
        if shutil.which(name):
            return cmd
    return None


def _play(path: Path) -> None:
    player = _find_player()
    if not player:
        print(f"未找到播放器（ffplay/mpv/afplay 等）。文件在：{path}")
        print("可手动播放，或装一个：apt install ffmpeg  /  brew install mpv")
        return
    print(f"\u25b6 \u64ad\u653e {path}")
    subprocess.run([*player, str(path)])


def cmd_say(cfg, args) -> None:
    voice = cfg.voices.get(args.voice)
    if voice is None:
        sys.exit(f"config 里没有音色 [tts.voices.{args.voice}]，已有：{list(cfg.voices)}")
    print(f"要合成：[{args.voice}] {args.text}")
    client = ComfyClient(cfg.tts_server)
    wav = _synthesize_line(args.text, voice, cfg, client, label="say")
    print(f"WAV 已生成：{wav}")
    if not args.no_play:
        _play(wav)


def _live_one_batch(channel, cfg, client) -> bool:
    """抓一批 -> 改写 -> 逐行合成并即时播放。播了内容返回 True。"""
    tz = ZoneInfo(cfg.timezone)
    clock = datetime.now(tz).strftime("%H:%M")
    state = load_state(cfg)
    items = fetch_new_items(channel, cfg, state, cfg.items_per_segment)
    if not items:
        return False
    save_state(cfg, state)  # 记下已播，避免下次重复

    print(f"[{channel.id}] {len(items)} 条，改写中…")
    lines = rewrite_segment(channel, items, cfg, clock)

    print(f"┌─ 播报稿（{channel.name}，共 {len(lines)} 行）")
    for i, ln in enumerate(lines, 1):
        print(f"│ {i:>2}. [{ln['lang']}] {ln['text']}")
    print("└─ 合一条播一条\n")

    for i, ln in enumerate(lines, 1):
        voice_name = channel.voice_en if ln["lang"] == "en" else channel.voice_zh
        voice = cfg.voices.get(voice_name)
        if voice is None:
            print(f"  [跳过] 没有音色 {voice_name}")
            continue
        wav = _synthesize_line(ln["text"], voice, cfg, client, label=f"{i}/{len(lines)}")
        _play(wav)  # 阻塞到这条播完，再合下一条
    return True


def cmd_live(cfg, args) -> None:
    """合一条播一条；--loop 时播完一批自动抓下一批，不间断。"""
    if _find_player() is None:
        print("没找到播放器，live 模式需要 ffplay/mpv/afplay。装一个：brew install mpv 或 apt install ffmpeg")
        return
    channel = next((c for c in cfg.channels if c.id == args.channel), None)
    if channel is None:
        sys.exit(f"没有频道 {args.channel}。已有：{[c.id for c in cfg.channels]}")

    client = ComfyClient(cfg.tts_server)

    if not args.loop:
        if not _live_one_batch(channel, cfg, client):
            print(f"[{channel.id}] 没有新内容。")
        else:
            print("\n播放完毕。")
        return

    # 循环电台模式：播完一批接着抓下一批，没有新内容就等一会儿再试
    print(f"📻 {channel.name} 电台循环中（Ctrl-C 退出）。无新闻时每 {args.wait}s 重试。\n")
    try:
        while True:
            played = _live_one_batch(channel, cfg, client)
            if not played:
                print(f"[{channel.id}] 暂无新内容，{args.wait}s 后再看…", flush=True)
                time.sleep(args.wait)
            else:
                print(f"\n[{channel.id}] 本批播完，继续下一批…\n", flush=True)
    except KeyboardInterrupt:
        print("\n已停止电台。")


def cmd_play(cfg, args) -> None:
    if not cfg.manifest_path.exists():
        sys.exit("还没有 channels.json，先 run 一次。")
    man = json.loads(cfg.manifest_path.read_text("utf-8"))
    ch = man.get("channels", {}).get(args.channel)
    if not ch or not ch.get("segments"):
        sys.exit(f"频道 {args.channel} 没有可播放的片段。已有：{list(man.get('channels', {}))}")
    seg = ch["segments"][-1]
    rel = seg["audio_url"].split("/newscast/", 1)[-1] if "/newscast/" in seg["audio_url"] \
        else f"{args.channel}/{seg['id']}.mp3"
    local = cfg.audio_dir / rel
    print(f"{ch['name']} \u00b7 {seg['title']} ({seg['duration']}s)")
    if not local.exists():
        sys.exit(f"本地找不到音频：{local}")
    _play(local)


def main() -> None:
    p = argparse.ArgumentParser(prog="newscast", description="双语新闻电台后端流水线")
    p.add_argument("-c", "--config", default="config.toml", help="配置文件路径")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("run", help="跑一遍所有频道")
    sp = sub.add_parser("loop", help="循环跑")
    sp.add_argument("--interval", type=int, default=3600, help="间隔秒数")

    sp = sub.add_parser("say", help="合成单句并试听")
    sp.add_argument("text", help="要合成的文字")
    sp.add_argument("--voice", default="anchor_zh_a", help="音色名（[tts.voices.*]）")
    sp.add_argument("--no-play", action="store_true", help="只生成不播放")

    sp = sub.add_parser("live", help="合一条播一条（抓新闻->改写->逐条合成并即时播放）")
    sp.add_argument("channel", help="频道 id")
    sp.add_argument("--loop", action="store_true", help="循环电台：播完一批自动抓下一批")
    sp.add_argument("--wait", type=int, default=300, help="--loop 时无新内容的重试间隔秒数")

    sp = sub.add_parser("play", help="播放某频道最新一段")
    sp.add_argument("channel", help="频道 id")

    args = p.parse_args()
    cfg = load_config(args.config)

    if args.command == "run":
        run_once(cfg)
    elif args.command == "loop":
        print(f"循环模式，每 {args.interval}s 一轮。Ctrl-C 退出。")
        while True:
            try:
                run_once(cfg)
            except KeyboardInterrupt:
                print("退出。")
                break
            except Exception as e:  # noqa: BLE001
                print(f"[error] 本轮失败: {e}")
            time.sleep(args.interval)
    elif args.command == "say":
        cmd_say(cfg, args)
    elif args.command == "live":
        cmd_live(cfg, args)
    elif args.command == "play":
        cmd_play(cfg, args)


if __name__ == "__main__":
    main()
