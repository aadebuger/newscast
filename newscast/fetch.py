"""抓取 RSS、去重。状态存在 data/state.json。"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

import feedparser
import httpx

from .config import Channel, Config


@dataclass
class NewsItem:
    headline: str
    summary: str
    source: str
    url: str
    hash: str


_TAG_RE = re.compile(r"<[^>]+>")


def _clean(text: str) -> str:
    text = _TAG_RE.sub(" ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def _item_hash(title: str, link: str) -> str:
    return hashlib.sha1(f"{title}|{link}".encode("utf-8")).hexdigest()[:16]


def load_state(cfg: Config) -> dict:
    if cfg.state_path.exists():
        return json.loads(cfg.state_path.read_text("utf-8"))
    return {"seen": {}, "seq": 0}


def save_state(cfg: Config, state: dict) -> None:
    cfg.state_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")


def _fetch_rss_items(channel: Channel, cfg: Config, state: dict, limit: int) -> list[NewsItem]:
    """抓 RSS，返回尚未播过的新条目，最多 limit 条。"""
    seen: set[str] = set(state["seen"].get(channel.id, []))
    items: list[NewsItem] = []
    for src in channel.sources:
        try:
            feed = feedparser.parse(src)
        except Exception as e:  # noqa: BLE001
            print(f"  [warn] 抓取失败 {src}: {e}")
            continue
        for entry in feed.entries:
            title = _clean(entry.get("title", ""))
            link = entry.get("link", "")
            if not title:
                continue
            h = _item_hash(title, link)
            if h in seen:
                continue
            summary = _clean(entry.get("summary", entry.get("description", "")))[:600]
            items.append(
                NewsItem(
                    headline=title,
                    summary=summary,
                    source=_clean(feed.feed.get("title", src)),
                    url=link,
                    hash=h,
                )
            )
            seen.add(h)
            if len(items) >= limit:
                break
        if len(items) >= limit:
            break
    # 回写已见集合（保留最近 500 条防止无限增长）
    state["seen"][channel.id] = list(seen)[-500:]
    return items


def _fetch_hotlist_items(channel: Channel, cfg: Config, state: dict, limit: int) -> list[NewsItem]:
    """从 DailyHotApi 抓热榜，返回尚未播过的新条目，最多 limit 条。"""
    if not cfg.hotlist_base:
        print("  [warn] 未配置 [hotlist] base_url，跳过")
        return []
    seen: set[str] = set(state["seen"].get(channel.id, []))
    items: list[NewsItem] = []
    with httpx.Client(timeout=30) as client:
        for board in channel.boards:
            try:
                r = client.get(f"{cfg.hotlist_base}/{board}")
                r.raise_for_status()
                data = r.json().get("data", [])
            except Exception as e:  # noqa: BLE001
                print(f"  [warn] 热榜抓取失败 {board}: {e}")
                continue
            for entry in data:
                title = _clean(entry.get("title", ""))
                if not title:
                    continue
                url = entry.get("url") or entry.get("mobileUrl") or ""
                h = _item_hash(title, board)  # 同一榜单内按标题去重
                if h in seen:
                    continue
                desc = _clean(entry.get("desc", ""))
                hot = entry.get("hot")
                summary = desc[:400]
                if hot:
                    summary = (summary + f"（热度 {hot}）").strip()
                items.append(
                    NewsItem(headline=title, summary=summary, source=board, url=url, hash=h)
                )
                seen.add(h)
                if len(items) >= limit:
                    break
            if len(items) >= limit:
                break
    state["seen"][channel.id] = list(seen)[-500:]
    return items


def fetch_new_items(channel: Channel, cfg: Config, state: dict, limit: int) -> list[NewsItem]:
    """按频道类型分发：rss / hotlist。"""
    if channel.is_hotlist:
        return _fetch_hotlist_items(channel, cfg, state, limit)
    return _fetch_rss_items(channel, cfg, state, limit)
