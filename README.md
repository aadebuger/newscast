# NewsCast — 双语新闻电台后端

把最新新闻做成一个「电台频道」：抓取新闻 → LLM 改写成中英双语播报稿 →
VoxCPM2 合成语音 → 滚动更新一份 `channels.json` + 音频文件。客户端只认这份清单，
按频道连续播放，像调台收音机一样。

```
新闻源 ──▶ 采集去重 ──▶ LLM 双语播报稿 ──▶ VoxCPM2 合成 ──▶ channels.json + 音频
 (RSS /                                  (远程 ComfyUI)      (滚动窗口)
  热榜)
```

支持两类频道：

- **RSS 频道** —— 订阅一组 RSS 源（科技、国际、财经等）。
- **热榜频道** —— 走自建的 [DailyHotApi](https://github.com/imsyy/DailyHotApi)，
  把知乎、澎湃、36氪、今日头条等平台的热榜当作「正在热议的话题」来解说。

每条新闻先用英文播一句、再用中文播一句，既是双语电台，也能当英语听力素材。

---

## 特性

- **双语播报** —— 每条新闻英文 + 中文各一句，LLM 改写成适合朗读的口语稿，而非生硬翻译。
- **两种新闻源** —— RSS 与热榜（DailyHotApi），同一套流水线处理。
- **多主播音色** —— 每个频道可指定中英两个音色，对应 ComfyUI 导出的 VoxCPM2 工作流。
- **逐行缓存** —— 按文本 + 音色 + seed 哈希缓存合成结果，没变的不重合成，省 GPU。
- **滚动清单** —— 每个频道在 `channels.json` 里保留最近 N 段，供客户端连续播放。
- **即时试听** —— `live` 命令在本机合一条播一条，`--loop` 可做不间断电台。
- **幂等可重跑** —— 已播内容记在 `state.json`，重复运行不会重播。

---

## 依赖

- Python ≥ 3.11，使用 [`uv`](https://docs.astral.sh/uv/)
- `ffmpeg` / `ffprobe`（音频拼接与转码）：`apt install ffmpeg` 或 `brew install ffmpeg`
- 一个 OpenAI 兼容的 LLM（改写播报稿），如 DeepSeek
- 远程 [ComfyUI](https://github.com/comfyanonymous/ComfyUI) + VoxCPM2 自定义节点（语音合成）
- 可选：自建 [DailyHotApi](https://github.com/imsyy/DailyHotApi)（热榜频道）
- 可选：本机命令行播放器（`ffplay` / `mpv` / `afplay`），仅 `live` / `play` 需要

---

## 快速开始

```bash
# 1. 解压并进入目录
unzip newscast.zip && cd newscast

# 2. 安装系统依赖
brew install ffmpeg            # 或 apt install ffmpeg

# 3. 准备 ComfyUI 工作流（见下文「导出工作流」）
#    把导出的 API 格式 JSON 覆盖到 workflows/tts_api.json

# 4. 改配置
vim config.toml                # 至少改 [tts].server 指向你的 ComfyUI

# 5. 设置 LLM 密钥
export NEWSCAST_LLM_API_KEY=sk-...

# 6. 先单句试听，确认 TTS 通
uv run newscast say "欢迎收听科技频道"

# 7. 跑一遍所有频道
uv run newscast run
```

---

## 配置（`config.toml`）

密钥不写进文件，走环境变量：

```bash
export NEWSCAST_LLM_API_KEY=sk-...
```

### `[llm]` —— 改写播报稿

| 字段 | 说明 |
| --- | --- |
| `base_url` | OpenAI 兼容的 chat/completions 端点 |
| `model` | 模型名 |
| `temperature` | 采样温度 |
| `items_per_segment` | 每个频道每次最多改写多少条进一段简报 |

### `[tts]` —— ComfyUI / VoxCPM2

| 字段 | 说明 |
| --- | --- |
| `server` | 远程 ComfyUI 地址，如 `10.8.0.12:8188` |
| `workflow_dir` | 存放导出的工作流 JSON 的目录 |
| `gap_seconds` | 行与行之间插入的静音秒数 |
| `sample_rate` / `channels` / `bitrate` | 输出音频统一规范化的参数 |

### `[tts.voices.*]` —— 音色

每个音色指向一份从 ComfyUI 导出的工作流 JSON。频道里的 `voice_en` / `voice_zh`
引用这里的名字。

```toml
[tts.voices.anchor_zh_a]
workflow = "tts_api.json"          # 纯 TTS，只需文本

[tts.voices.anchor_en_b]
workflow = "clone_api.json"        # 克隆音色
reference = "voices/en_b.wav"      # 参考音频
```

| 字段 | 适用模式 | 说明 |
| --- | --- | --- |
| `workflow` | 全部 | `workflow_dir` 下的 API 格式 JSON 文件名 |
| `reference` | clone / ultimate | 参考音频路径 |
| `prompt_text` | ultimate | 参考音频的逐字稿 |
| `voice_description` | design | 自然语言音色描述 |
| `seed` | 全部（可选） | 固定 seed；不填则按文本派生 |

### `[publish]` —— 产出与托管

| 字段 | 说明 |
| --- | --- |
| `audio_dir` | 音频文件输出目录 |
| `manifest_path` | `channels.json` 路径 |
| `public_base_url` | 音频对外可访问的基地址（写进 manifest 的 `audio_url`） |
| `keep_segments` | 每个频道在 manifest 里保留多少段 |
| `timezone` | 时间戳与标题里的整点所用时区 |

### `[hotlist]` —— 热榜源

| 字段 | 说明 |
| --- | --- |
| `base_url` | 自建 DailyHotApi 地址，如 `http://10.8.0.12:6688` |

### `[[channels]]` —— 频道

```toml
[[channels]]
id = "tech"
name = "科技"
voice_en = "anchor_en_a"           # 引用 [tts.voices.*]
voice_zh = "anchor_zh_a"
sources = [                        # type 默认 rss
    "https://feeds.arstechnica.com/arstechnica/index",
]

[[channels]]
id = "hot"
name = "热点"
type = "hotlist"                   # 走 DailyHotApi
voice_en = "anchor_en_a"
voice_zh = "anchor_zh_a"
boards = ["zhihu", "thepaper", "36kr", "toutiao"]
```

| 字段 | 说明 |
| --- | --- |
| `id` / `name` | 频道标识与显示名 |
| `type` | `rss`（默认）或 `hotlist` |
| `voice_en` / `voice_zh` | 中英文音色名 |
| `sources` | RSS 频道的 feed URL 列表 |
| `boards` | 热榜频道的榜单名列表（DailyHotApi 的路由名） |

---

## 导出工作流

仓库里的 `workflows/tts_api.json` / `clone_api.json` 是占位骨架，**必须用你自己
ComfyUI 导出的替换**。步骤：

1. ComfyUI 设置里打开 **Enable Dev mode Options**（开发者模式）。
2. 在画布上搭好能正常出声的 VoxCPM2 合成图（加载器 → 生成节点 → SaveAudio），
   先手动 Queue 一次确认能出声。
3. 点 **Save (API Format)**，把得到的 JSON 放进 `workflow_dir`，文件名对应
   `[tts.voices.*].workflow`。

NewsCast 在每次合成时复制该工作流，只改 `text` / `seed` 与 `SaveAudio` 的
`filename_prefix`，其余连线（如加载器到生成节点的 `model` 连线）原样保留。
合成参数（`cfg_value`、`inference_timesteps` 等）用你工作流里存的值——想调质量
就在 ComfyUI 里改好再导出。

> 提示：可先用 `voxcpm2_cli.py`（仓库内附）单独验证某份工作流在 ComfyUI 上能跑通：
> `uv run python voxcpm2_cli.py workflows/tts_api.json --server 10.8.0.12:8188 --text "测试"`

---

## 命令

```bash
uv run newscast run                          # 跑一遍所有频道，更新 channels.json
uv run newscast loop --interval 3600         # 每小时循环跑
uv run newscast say "测试一句" --voice anchor_zh_a   # 合成单句并试听
uv run newscast say "hi" --voice anchor_en_a --no-play  # 只生成不播
uv run newscast live tech                    # 合一条播一条（本机试听）
uv run newscast live world --loop --wait 120 # 不间断电台：播完一批再抓下一批
uv run newscast play tech                    # 播放某频道最新一段
```

全局参数 `-c/--config` 指定配置文件路径（默认 `config.toml`）。

### 后台运行

```bash
./run.sh 3600                                # 用 screen 挂后台循环
screen -r newscast                           # 查看日志，Ctrl-A D 退出回终端
screen -S newscast -X quit                   # 停止
```

---

## 托管音频

把 `data/` 用任意静态服务器暴露（与 `public_base_url` 对齐），例如：

```bash
cd data && uv run python -m http.server 8080
```

再经反向隧道映射到公网即可，客户端按 `channels.json` 拉取。

---

## `channels.json` 结构

```json
{
  "updated_at": "2026-05-29T10:00:00+08:00",
  "channels": {
    "tech": {
      "id": "tech",
      "name": "科技",
      "updated_at": "2026-05-29T10:00:00+08:00",
      "segments": [
        {
          "id": "tech-20260529T1000",
          "seq": 142,
          "title": "科技频道 · 10:00 简报",
          "audio_url": "http://.../newscast/tech/tech-20260529T1000.mp3",
          "duration": 213.4,
          "published": "2026-05-29T10:00:00+08:00",
          "items": [
            { "headline": "...", "source": "...", "url": "..." }
          ]
        }
      ]
    }
  }
}
```

客户端拿到某频道的 `segments`，按 `seq` 顺序连续播，快播完时再拉一次清单预取新段，
做到「选台就一直播」。

---

## 工作原理

1. **采集**（`fetch.py`）—— 按频道类型分发：RSS 用 `feedparser` 抓取，热榜 GET
   DailyHotApi 的 `/{board}`。两者都按内容哈希去重，已见集合记在 `state.json`。
2. **改写**（`rewrite.py`）—— 把一批新闻交给 LLM，严格返回 JSON 行列表。RSS 与热榜
   用不同的 system prompt：热榜明确告知模型这些是关键词、不要编造具体数字。失败时
   回退为直接念标题。
3. **合成**（`comfy.py` + `tts.py`）—— 逐行在远程 ComfyUI 上跑 VoxCPM2 工作流；
   clone / ultimate 模式自动上传参考音频并 patch `LoadAudio` 节点。每行按
   文本 + 音色 + seed 哈希缓存。seed 派生时钳在 ComfyUI 的 int32 上限内。
4. **拼接** —— 用 ffmpeg 把各行音频 + 静音拼成一整段，统一重编码归一化。
5. **发布**（`pipeline.py`）—— 维护每个频道的滚动窗口，写出 `channels.json`。

---

## 目录结构

```
newscast/
├── newscast/
│   ├── cli.py        # 命令行入口：run / loop / say / live / play
│   ├── config.py     # 加载 config.toml + 环境变量密钥
│   ├── fetch.py      # RSS / 热榜采集与去重
│   ├── rewrite.py    # LLM 改写双语播报稿
│   ├── comfy.py      # 驱动远程 ComfyUI 的 VoxCPM2 工作流
│   ├── tts.py        # 逐行合成 + 缓存 + ffmpeg 拼接
│   └── pipeline.py   # 串起全流程 + 滚动 manifest
├── workflows/        # ComfyUI 导出的 API 格式工作流（占位，需替换）
├── voices/           # clone 音色的参考音频
├── config.toml       # 配置
├── run.sh            # screen 后台循环脚本
└── voxcpm2_cli.py    # 独立的 ComfyUI VoxCPM2 调试 CLI
```

---

## 路线图

- [ ] 热榜 enrichment：对热搜关键词先 web 搜索补背景，再写稿（更实、不空泛）
- [ ] AirPlay 推流：`live` / `play` 加 `--airplay`，经 pyatv RAOP 推到接收端
- [ ] 客户端：iOS `AVQueuePlayer` 连播 + 锁屏控制（电台式连播体验）

---

## 致谢

- [ComfyUI](https://github.com/comfyanonymous/ComfyUI) 与 VoxCPM2
- [DailyHotApi](https://github.com/imsyy/DailyHotApi)（热榜聚合）
