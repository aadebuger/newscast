"""把新闻条目改写成中英双语播报稿（电台口吻）。"""
from __future__ import annotations

import json

import httpx

from .config import Channel, Config
from .fetch import NewsItem

SYSTEM_PROMPT = """\
You are the scriptwriter for a bilingual (English + Chinese) news radio channel.
You will receive a list of news items. Produce a spoken-radio script.

Hard rules:
- Output ONLY a JSON object, no markdown, no code fences, no commentary.
- Schema: {"lines": [{"lang": "en"|"zh", "text": "..."}]}
- For EACH news item: first an English line conveying it, then a Chinese line
  conveying the same thing. The Chinese is a natural rendition for a Chinese
  listener, NOT a literal word-for-word translation.
- Open with one short English intro line and its Chinese counterpart that names
  the channel. Add brief, natural transitions between items ("Next," / "接下来").
  End with one short English sign-off line and its Chinese counterpart.
- Spoken style: short sentences, no URLs, no parentheses, no markdown, no list
  markers, no quotation marks around the whole text. Spell out abbreviations and
  numbers the way a host would say them. Each line should read aloud in ~10-25s.
- Be faithful to the source; do not invent facts. If an item is thin, keep it brief.
"""

HOTLIST_SYSTEM_PROMPT = """\
You are the scriptwriter for a bilingual (English + Chinese) radio segment about
what is TRENDING in China right now. You receive a list of trending topics; each
is just a short headline plus a popularity score, with little or no body text.

Hard rules:
- Output ONLY a JSON object, no markdown, no code fences, no commentary.
- Schema: {"lines": [{"lang": "en"|"zh", "text": "..."}]}
- For EACH topic: a Chinese line that states the topic and, in one sentence,
  what it is generally about / why people are likely discussing it; then an
  English line that conveys the same to a non-Chinese audience, explicitly
  framing it as something trending in China.
- Open with one short English intro line and its Chinese counterpart naming the
  channel as a roundup of trending topics. Add brief transitions. End with a
  short English sign-off and its Chinese counterpart.
- Spoken style: short sentences, no URLs, no hashtags, no parentheses, no
  markdown. Read aloud in ~10-25s per line.
- These are trending keywords, not verified reports. Do NOT fabricate specific
  facts, numbers, or quotes. If you are unsure what a topic refers to, say it is
  trending and keep it general rather than inventing details.
"""


def _build_user_prompt(channel: Channel, items: list[NewsItem], clock: str) -> str:
    lines = [f"Channel: {channel.name} ({channel.id}). Local time: {clock}.", "", "News items:"]
    for i, it in enumerate(items, 1):
        lines.append(f"{i}. {it.headline}")
        if it.summary:
            lines.append(f"   summary: {it.summary}")
    return "\n".join(lines)


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end != -1:
        text = text[start : end + 1]
    return json.loads(text)


def rewrite_segment(
    channel: Channel, items: list[NewsItem], cfg: Config, clock: str
) -> list[dict]:
    """返回 [{"lang": "...", "text": "..."}] 行列表。失败时回退到原标题。"""
    headers = {"Content-Type": "application/json"}
    if cfg.llm_api_key:
        headers["Authorization"] = f"Bearer {cfg.llm_api_key}"

    system_prompt = HOTLIST_SYSTEM_PROMPT if channel.is_hotlist else SYSTEM_PROMPT
    payload = {
        "model": cfg.llm_model,
        "temperature": cfg.llm_temperature,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": _build_user_prompt(channel, items, clock)},
        ],
    }
    try:
        with httpx.Client(timeout=120) as client:
            r = client.post(
                f"{cfg.llm_base_url}/chat/completions", headers=headers, json=payload
            )
            r.raise_for_status()
            content = r.json()["choices"][0]["message"]["content"]
        data = _extract_json(content)
        lines = [
            {"lang": ln["lang"], "text": ln["text"].strip()}
            for ln in data.get("lines", [])
            if ln.get("text", "").strip() and ln.get("lang") in ("en", "zh")
        ]
        if lines:
            return lines
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] 改写失败，回退原文: {e}")

    # 回退：直接念标题
    fallback: list[dict] = [{"lang": "zh", "text": f"{channel.name}频道，最新简报。"}]
    for it in items:
        fallback.append({"lang": "en", "text": it.headline})
    return fallback
