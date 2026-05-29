"""逐行在远程 ComfyUI 上跑 VoxCPM2 合成，缓存，再用 ffmpeg 拼成一段音频。"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from .comfy import ComfyClient, detect_mode, patch_workflow
from .config import Channel, Config, Voice


def _ensure_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        raise RuntimeError("需要 ffmpeg / ffprobe，请先安装：apt install ffmpeg")


def _seed_for(text: str, voice_name: str) -> int:
    """从文本派生稳定 seed，保证同一行每次合成一致、缓存有意义。
    ComfyUI 的 seed 上限是 int32 max (2147483647)，故对其取模。"""
    h = hashlib.sha1(f"{voice_name}|{text}".encode("utf-8")).hexdigest()
    return int(h[:8], 16) % 2147483647  # 0 .. 2^31-2


def _line_key(voice: Voice, text: str, seed: int) -> str:
    return hashlib.sha1(
        f"{voice.workflow}|{voice.reference}|{text}|{seed}".encode("utf-8")
    ).hexdigest()


def _load_workflow(voice: Voice, cfg: Config) -> dict:
    path = cfg.workflow_dir / voice.workflow
    if not path.exists():
        raise FileNotFoundError(f"找不到 workflow：{path}（请从 ComfyUI 用「Save (API Format)」导出）")
    return json.loads(path.read_text("utf-8"))


def _synthesize_line(
    text: str, voice: Voice, cfg: Config, client: ComfyClient, label: str = ""
) -> Path:
    """在 ComfyUI 上合成一行，命中缓存则直接返回本地 wav。"""
    cfg.cache_dir.mkdir(parents=True, exist_ok=True)
    seed = voice.seed if voice.seed is not None else _seed_for(text, voice.name)
    key = _line_key(voice, text, seed)
    out = cfg.cache_dir / f"{key}.wav"
    if out.exists():
        print(f"    {label} [缓存] ({voice.name}) {text}")
        return out

    print(f"    {label} [合成] ({voice.name}/seed={seed}) {text}")
    workflow = _load_workflow(voice, cfg)
    mode = detect_mode(workflow)

    uploaded_ref = None
    if mode in ("clone", "ultimate"):
        if not voice.reference:
            raise RuntimeError(f"音色 {voice.name} 用的是 {mode} workflow，但没配 reference 音频")
        ref_path = voice.reference
        rp = Path(ref_path)
        if not rp.is_absolute():
            rp = cfg.root / rp
        if not rp.exists():
            raise FileNotFoundError(f"参考音频不存在：{rp}")
        uploaded_ref = client.upload_file(str(rp))

    patched = patch_workflow(
        workflow,
        text=text,
        seed=seed,
        uploaded_reference=uploaded_ref,
        prompt_text=voice.prompt_text,
        voice_description=voice.voice_description,
        prefix=f"newscast_{voice.name}",
    )
    audio = client.synthesize(patched)
    out.write_bytes(audio)
    return out


def _silence(cfg: Config) -> Path:
    """生成一段标准化的静音（缓存）。"""
    cfg.cache_dir.mkdir(parents=True, exist_ok=True)
    sil = cfg.cache_dir / f"_silence_{cfg.gap_seconds}.mp3"
    if not sil.exists():
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi",
                "-i", f"anullsrc=r={cfg.sample_rate}:cl=mono",
                "-t", str(cfg.gap_seconds), "-b:a", cfg.bitrate, str(sil),
            ],
            check=True, capture_output=True,
        )
    return sil


def _duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    try:
        return round(float(out), 2)
    except ValueError:
        return 0.0


def synthesize_segment(
    lines: list[dict], channel: Channel, cfg: Config, out_path: Path
) -> float:
    """合成整段并拼接，返回时长（秒）。"""
    _ensure_ffmpeg()
    silence = _silence(cfg)
    client = ComfyClient(cfg.tts_server)

    # 先把整段要合成的稿子打印出来，方便核对
    print(f"  ┌─ 播报稿（{channel.name}，共 {len(lines)} 行）")
    for i, ln in enumerate(lines, 1):
        print(f"  │ {i:>2}. [{ln['lang']}] {ln['text']}")
    print(f"  └─ 开始合成")

    parts: list[Path] = []
    for i, ln in enumerate(lines, 1):
        voice_name = channel.voice_en if ln["lang"] == "en" else channel.voice_zh
        voice = cfg.voices.get(voice_name)
        if voice is None:
            raise RuntimeError(f"config 里没有定义音色 [tts.voices.{voice_name}]")
        parts.append(
            _synthesize_line(ln["text"], voice, cfg, client, label=f"{i}/{len(lines)}")
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as lf:
        for i, p in enumerate(parts):
            lf.write(f"file '{p.as_posix()}'\n")
            if i != len(parts) - 1:
                lf.write(f"file '{silence.as_posix()}'\n")
        list_file = lf.name

    # 统一重编码归一化，避免不同片段参数不一致导致拼接出错
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_file,
            "-ar", str(cfg.sample_rate), "-ac", str(cfg.audio_channels),
            "-b:a", cfg.bitrate, str(out_path),
        ],
        check=True, capture_output=True,
    )
    Path(list_file).unlink(missing_ok=True)
    dur = _duration(out_path)
    # 提示如何试听
    print(f"  ♪ 生成 {out_path}  ({dur}s)")
    print(f"    试听: ffplay -autoexit -nodisp '{out_path}'   "
          f"(或 mpv / afplay / 直接打开)")
    return dur
