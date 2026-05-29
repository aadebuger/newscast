"""驱动远程 ComfyUI 上的 VoxCPM2 工作流。

改编自用户验证过的 voxcpm2_cli.py 的 ComfyClient：提交 workflow、
WebSocket 监听执行、下载产物。这里额外提供 synthesize() —— 跑完直接
返回第一个音频产物的字节，供 NewsCast 缓存使用。
"""
from __future__ import annotations

import copy
import io
import json
import mimetypes
import os
import time
import urllib.parse
import urllib.request
import uuid
from typing import Optional

try:
    import websocket  # websocket-client
except ImportError as e:  # pragma: no cover
    raise SystemExit(
        "需要 websocket-client：uv add websocket-client（或 uv pip install websocket-client）"
    ) from e


_GENERATOR_CLASSES = {
    "VoxCPM2TTS": "tts",
    "VoxCPM2Design": "design",
    "VoxCPM2Clone": "clone",
    "VoxCPM2UltimateClone": "ultimate",
}


def detect_mode(workflow: dict) -> str:
    for node in workflow.values():
        cls = node.get("class_type") if isinstance(node, dict) else None
        if cls in _GENERATOR_CLASSES:
            return _GENERATOR_CLASSES[cls]
    raise ValueError("workflow 里找不到 VoxCPM2 生成节点")


def _find_first(workflow: dict, class_type: str) -> Optional[str]:
    for node_id, node in workflow.items():
        if isinstance(node, dict) and node.get("class_type") == class_type:
            return node_id
    return None


def patch_workflow(
    workflow: dict,
    *,
    text: str,
    seed: int,
    uploaded_reference: Optional[str] = None,
    prompt_text: Optional[str] = None,
    voice_description: Optional[str] = None,
    style_hint: Optional[str] = None,
    prefix: str = "newscast",
) -> dict:
    """复制并打补丁，返回新 workflow（不改原对象）。"""
    wf = copy.deepcopy(workflow)
    mode = detect_mode(wf)
    gen_class = {v: k for k, v in _GENERATOR_CLASSES.items()}[mode]
    gen_id = _find_first(wf, gen_class)
    gen = wf[gen_id].setdefault("inputs", {})

    gen["text"] = text
    gen["seed"] = int(seed) % 2147483647  # ComfyUI seed 上限 int32 max
    if mode == "design" and voice_description is not None:
        gen["voice_description"] = voice_description
    if mode == "clone" and style_hint is not None:
        gen["style_hint"] = style_hint
    if mode == "ultimate" and prompt_text is not None:
        gen["prompt_text"] = prompt_text

    if mode in ("clone", "ultimate") and uploaded_reference is not None:
        load_id = _find_first(wf, "LoadAudio")
        if load_id is None:
            raise RuntimeError("clone/ultimate workflow 缺少 LoadAudio 节点")
        wf[load_id].setdefault("inputs", {})["audio"] = uploaded_reference

    unique = f"{prefix}_{mode}_{int(time.time() * 1000)}_{seed}"
    for node in wf.values():
        if isinstance(node, dict) and node.get("class_type") == "SaveAudio":
            node.setdefault("inputs", {})["filename_prefix"] = unique
    return wf


class ComfyClient:
    def __init__(self, server: str):
        if "://" in server:
            server = server.split("://", 1)[1]
        self.server = server
        self.client_id = str(uuid.uuid4())
        self._upload_cache: dict[str, str] = {}

    @property
    def http_base(self) -> str:
        return f"http://{self.server}"

    @property
    def ws_url(self) -> str:
        return f"ws://{self.server}/ws?clientId={self.client_id}"

    def upload_file(self, path: str) -> str:
        """上传参考音频到 ComfyUI input；同一路径只上传一次。"""
        if path in self._upload_cache:
            return self._upload_cache[path]
        filename = os.path.basename(path)
        mime, _ = mimetypes.guess_type(path)
        mime = mime or "application/octet-stream"
        boundary = f"----nc{uuid.uuid4().hex}"
        with open(path, "rb") as f:
            payload = f.read()
        body = io.BytesIO()
        body.write(f"--{boundary}\r\n".encode())
        body.write(
            f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'.encode()
        )
        body.write(f"Content-Type: {mime}\r\n\r\n".encode())
        body.write(payload)
        body.write(b"\r\n")
        body.write(f"--{boundary}\r\n".encode())
        body.write(b'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n')
        body.write(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            f"{self.http_base}/upload/image",
            data=body.getvalue(),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            name = json.loads(resp.read())["name"]
        self._upload_cache[path] = name
        return name

    def submit(self, workflow: dict) -> str:
        payload = json.dumps({"prompt": workflow, "client_id": self.client_id}).encode()
        req = urllib.request.Request(
            f"{self.http_base}/prompt",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
        if "error" in data:
            raise RuntimeError(f"workflow 被拒绝: {data['error']}")
        return data["prompt_id"]

    def view(self, filename: str, subfolder: str = "", folder_type: str = "output") -> bytes:
        params = urllib.parse.urlencode(
            {"filename": filename, "subfolder": subfolder, "type": folder_type}
        )
        with urllib.request.urlopen(f"{self.http_base}/view?{params}", timeout=60) as resp:
            return resp.read()

    def history(self, prompt_id: str) -> dict:
        with urllib.request.urlopen(
            f"{self.http_base}/history/{prompt_id}", timeout=30
        ) as resp:
            return json.loads(resp.read()).get(prompt_id, {})

    def _wait(self, prompt_id: str) -> None:
        ws = websocket.WebSocket()
        ws.connect(self.ws_url, timeout=60)
        try:
            while True:
                msg = ws.recv()
                if not isinstance(msg, str):
                    continue
                ev = json.loads(msg)
                data = ev.get("data", {})
                if data.get("prompt_id") not in (None, prompt_id):
                    continue
                if ev.get("type") == "executing" and data.get("node") is None:
                    break
                if ev.get("type") == "execution_error":
                    raise RuntimeError(f"节点失败: {data}")
        finally:
            ws.close()

    def synthesize(self, workflow: dict) -> bytes:
        """提交一个已打好补丁的 workflow，返回第一个音频产物的字节。"""
        prompt_id = self.submit(workflow)
        self._wait(prompt_id)
        outputs = self.history(prompt_id).get("outputs", {})
        for node_outputs in outputs.values():
            for items in node_outputs.values():
                if not isinstance(items, list):
                    continue
                for item in items:
                    fn = item.get("filename")
                    if fn:
                        return self.view(
                            fn, item.get("subfolder", ""), item.get("type", "output")
                        )
        raise RuntimeError("workflow 执行完成但没有音频产物")
