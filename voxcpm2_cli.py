#!/usr/bin/env python3
"""
voxcpm2_cli.py — Mac-side CLI that runs VoxCPM2 workflows on a remote
ComfyUI server.

Usage::

    uv run python voxcpm2_cli.py cli_workflows/tts_api.json \\
        --server 10.8.0.12:8188 --text "Hello, world." --seed 42

    uv run python voxcpm2_cli.py cli_workflows/clone_api.json \\
        --reference-audio my_voice.wav --text "Cloned hello." --seed 7

The CLI:

1. Auto-detects the workflow mode from its node class types.
2. Uploads any reference audio to ComfyUI's input folder.
3. Patches the workflow JSON with user inputs.
4. Submits and monitors execution via WebSocket.
5. Downloads the resulting WAV(s) into ./out/.

Requires only ``websocket-client`` beyond the Python stdlib.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Optional

try:
    import websocket  # websocket-client
except ImportError:
    sys.exit("This CLI requires `websocket-client`. Install with: uv pip install websocket-client")


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

class ComfyClient:
    def __init__(self, server: str):
        if "://" in server:
            server = server.split("://", 1)[1]
        self.server = server
        self.client_id = str(uuid.uuid4())

    @property
    def http_base(self) -> str:
        return f"http://{self.server}"

    @property
    def ws_url(self) -> str:
        return f"ws://{self.server}/ws?clientId={self.client_id}"

    # ----- HTTP -----

    def upload_file(self, path: str) -> str:
        """Multipart upload to /upload/image; returns the server-side filename."""
        import io
        import mimetypes

        filename = os.path.basename(path)
        mime, _ = mimetypes.guess_type(path)
        mime = mime or "application/octet-stream"
        boundary = f"----cli{uuid.uuid4().hex}"

        with open(path, "rb") as f:
            payload = f.read()

        body = io.BytesIO()
        body.write(f"--{boundary}\r\n".encode())
        body.write(f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'.encode())
        body.write(f"Content-Type: {mime}\r\n\r\n".encode())
        body.write(payload)
        body.write(b"\r\n")
        body.write(f"--{boundary}\r\n".encode())
        body.write(b'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n')
        body.write(f"--{boundary}--\r\n".encode())

        request = urllib.request.Request(
            f"{self.http_base}/upload/image",
            data=body.getvalue(),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            data = json.loads(response.read())
        return data["name"]

    def submit(self, workflow: dict) -> str:
        payload = json.dumps({"prompt": workflow, "client_id": self.client_id}).encode()
        request = urllib.request.Request(
            f"{self.http_base}/prompt",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.loads(response.read())
        if "error" in data:
            raise RuntimeError(f"Workflow rejected: {data['error']}")
        return data["prompt_id"]

    def view(self, filename: str, subfolder: str = "", folder_type: str = "output") -> bytes:
        params = urllib.parse.urlencode(
            {"filename": filename, "subfolder": subfolder, "type": folder_type}
        )
        with urllib.request.urlopen(f"{self.http_base}/view?{params}", timeout=60) as response:
            return response.read()

    def history(self, prompt_id: str) -> dict:
        with urllib.request.urlopen(f"{self.http_base}/history/{prompt_id}", timeout=30) as response:
            data = json.loads(response.read())
        return data.get(prompt_id, {})

    # ----- WebSocket monitor + run -----

    def run(self, workflow: dict, output_dir: str) -> list[str]:
        prompt_id = self.submit(workflow)
        print(f"  Submitted ({prompt_id[:8]})")

        ws = websocket.WebSocket()
        ws.connect(self.ws_url, timeout=60)
        try:
            while True:
                message = ws.recv()
                if not isinstance(message, str):
                    continue
                event = json.loads(message)
                etype = event.get("type")
                data = event.get("data", {})

                if data.get("prompt_id") not in (None, prompt_id):
                    continue

                if etype == "executing":
                    node = data.get("node")
                    if node is None:
                        break
                    print(f"  ▸ {node}", flush=True)
                elif etype == "progress":
                    cur, total = data.get("value", 0), data.get("max", 1)
                    print(f"    {cur}/{total}", end="\r", flush=True)
                elif etype == "execution_error":
                    raise RuntimeError(f"Node failed: {data}")
        finally:
            ws.close()

        print()
        history = self.history(prompt_id)
        outputs = history.get("outputs", {})
        os.makedirs(output_dir, exist_ok=True)
        saved: list[str] = []
        for node_id, node_outputs in outputs.items():
            for kind, items in node_outputs.items():
                if not isinstance(items, list):
                    continue
                for item in items:
                    filename = item.get("filename")
                    if not filename:
                        continue
                    data = self.view(
                        filename,
                        item.get("subfolder", ""),
                        item.get("type", "output"),
                    )
                    local = os.path.join(output_dir, filename)
                    with open(local, "wb") as f:
                        f.write(data)
                    saved.append(local)
                    print(f"  ✓ {local} ({len(data)//1024} KB)")
        return saved


# ---------------------------------------------------------------------------
# Workflow patching
# ---------------------------------------------------------------------------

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
    raise ValueError("No VoxCPM2 generator node found in workflow.")


def patch_workflow(
    workflow: dict,
    mode: str,
    args: argparse.Namespace,
    uploaded_reference: Optional[str],
) -> None:
    """In-place mutate `workflow`. Caller has already deep-copied."""

    # Find nodes by class type.
    def find_first(class_type: str) -> Optional[str]:
        for node_id, node in workflow.items():
            if isinstance(node, dict) and node.get("class_type") == class_type:
                return node_id
        return None

    # Generator node
    gen_class_by_mode = {
        "tts": "VoxCPM2TTS",
        "design": "VoxCPM2Design",
        "clone": "VoxCPM2Clone",
        "ultimate": "VoxCPM2UltimateClone",
    }
    gen_id = find_first(gen_class_by_mode[mode])
    if gen_id is None:
        raise RuntimeError(f"No {gen_class_by_mode[mode]} node found")

    gen_inputs = workflow[gen_id].setdefault("inputs", {})
    if args.text is not None:
        gen_inputs["text"] = args.text
    if args.cfg is not None:
        gen_inputs["cfg_value"] = float(args.cfg)
    if args.timesteps is not None:
        gen_inputs["inference_timesteps"] = int(args.timesteps)
    if args.seed is not None:
        gen_inputs["seed"] = int(args.seed)

    if mode == "design" and args.voice_description is not None:
        gen_inputs["voice_description"] = args.voice_description
    if mode == "clone" and args.style_hint is not None:
        gen_inputs["style_hint"] = args.style_hint
    if mode == "ultimate" and args.prompt_text is not None:
        gen_inputs["prompt_text"] = args.prompt_text

    # LoadAudio node (clone / ultimate)
    if mode in ("clone", "ultimate") and uploaded_reference is not None:
        load_id = find_first("LoadAudio")
        if load_id is None:
            raise RuntimeError("Workflow has no LoadAudio node for the reference audio.")
        workflow[load_id].setdefault("inputs", {})["audio"] = uploaded_reference

    # SaveAudio: force a unique filename_prefix so repeated runs don't collide.
    base_prefix = args.prefix or f"voxcpm2_{mode}"
    unique = f"{base_prefix}_{int(time.time())}_{args.seed or 'x'}"
    for node in workflow.values():
        if isinstance(node, dict) and node.get("class_type") == "SaveAudio":
            node.setdefault("inputs", {})["filename_prefix"] = unique


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1])
    parser.add_argument("workflow", type=Path, help="Path to an API-format workflow JSON")
    parser.add_argument("--server", default=os.environ.get("COMFY_SERVER", "127.0.0.1:8188"))
    parser.add_argument("--text", help="Text to synthesize")
    parser.add_argument("--cfg", type=float, help="CFG guidance scale")
    parser.add_argument("--timesteps", type=int, help="Diffusion timesteps")
    parser.add_argument("--seed", type=int, help="RNG seed (0 = random)")
    parser.add_argument("--prefix", help="SaveAudio filename prefix")
    parser.add_argument("--output-dir", default="./out", help="Local directory for downloaded WAVs")

    # Mode-specific
    parser.add_argument("--voice-description", help="(design mode) Natural-language voice description")
    parser.add_argument("--style-hint", help="(clone mode) Optional style instruction")
    parser.add_argument("--prompt-text", help="(ultimate mode) Exact transcript of reference audio")
    parser.add_argument("--reference-audio", type=Path, help="(clone / ultimate) Path to local reference WAV")
    args = parser.parse_args()

    workflow = json.loads(args.workflow.read_text())
    mode = detect_mode(workflow)
    print(f"Mode detected: {mode}")

    client = ComfyClient(args.server)

    uploaded_ref: Optional[str] = None
    if mode in ("clone", "ultimate"):
        if not args.reference_audio:
            sys.exit(f"{mode} mode requires --reference-audio")
        if not args.reference_audio.exists():
            sys.exit(f"Reference audio not found: {args.reference_audio}")
        print(f"Uploading {args.reference_audio.name}...")
        uploaded_ref = client.upload_file(str(args.reference_audio))
        print(f"  → {uploaded_ref}")
        if mode == "ultimate" and not args.prompt_text:
            sys.exit("ultimate mode requires --prompt-text")

    patch_workflow(workflow, mode, args, uploaded_ref)

    print("Running workflow...")
    saved = client.run(workflow, args.output_dir)
    if not saved:
        print("Warning: no files produced", file=sys.stderr)
        return 1
    print(f"\nSaved {len(saved)} file(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
