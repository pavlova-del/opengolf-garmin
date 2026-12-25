#!/usr/bin/env python3
"""
Scale-to-zero Modal Serverless GPU deployment for OpenGolf AI Course Extraction.

Architecture:
  - Hosts the trained GolfUNet checkpoint + permanently caches extracted course JSONs
    in a Modal Volume ("opengolf-ai-cache") so each unmapped course is only ever
    extracted once (~$0.002 on T4 GPU, inside Modal's $30/mo free credits).
  - Exposes POST /extract returning the exact OpenGolf bundle JSON expected by
    server/app.py (when OPENGOLF_AI_URL is configured on Render).

Deploy instructions:
  1. pip install modal && modal setup
  2. Upload trained checkpoint once:
       modal volume create opengolf-ai-cache
       modal volume put opengolf-ai-cache ai_extractor/checkpoints/golf_unet.pt /models/golf_unet.pt
  3. Optional bearer auth secret:
       modal secret create opengolf-ai-secret OPENGOLF_AI_TOKEN=<random-token>
  4. Deploy:
       modal deploy ai_extractor/modal_app.py
  5. Set OPENGOLF_AI_URL (printed by `modal deploy`) and OPENGOLF_AI_TOKEN on Render.
"""
from __future__ import annotations

import hashlib
import json
import os
import time

import modal

APP_NAME = "opengolf-ai-extractor"
VOLUME_NAME = "opengolf-ai-cache"
CACHE_ROOT = "/cache"
MODEL_PATH = f"{CACHE_ROOT}/models/golf_unet.pt"
BUNDLE_DIR = f"{CACHE_ROOT}/bundles"
STATS_PATH = f"{CACHE_ROOT}/stats.json"
PAID_DIR = f"{CACHE_ROOT}/paid_courses"

stats_image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install("fastapi[standard]>=0.115.0")
    .add_local_file("server/stats_store.py", "/app/stats_store.py")
)

image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("libgl1", "libglib2.0-0")
    .pip_install(
        "fastapi[standard]>=0.115.0",
        "numpy>=1.26.0",
        "opencv-python-headless>=4.9.0",
        "pillow>=10.0.0",
        "requests>=2.31.0",
        "torch>=2.4.0",
        "torchvision>=0.19.0",
    )
    .add_local_file("extract_course.py", "/app/extract_course.py")
    .add_local_dir("server", "/app/server")
    .add_local_dir(
        "ai_extractor",
        "/app/ai_extractor",
        ignore=["data/**", "checkpoints/**", "out/**", "__pycache__/**"],
    )
)

volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)
app = modal.App(APP_NAME, image=image)

with image.imports():
    from fastapi import HTTPException, Request


@app.cls(
    cpu=4.0,
    memory=4096,
    scaledown_window=10,
    timeout=90,
    volumes={CACHE_ROOT: volume},
    secrets=[modal.Secret.from_name("opengolf-ai-secret")],
)
class GolfExtractorService:
    @modal.enter()
    def startup(self):
        import sys
        import torch

        if "/app" not in sys.path:
            sys.path.insert(0, "/app")
        from ai_extractor.extract import load_model

        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.model = load_model(MODEL_PATH, self.device)
        os.makedirs(BUNDLE_DIR, exist_ok=True)

    def _bundle_path(self, osm_id: str) -> str:
        safe = hashlib.sha256(osm_id.encode("utf-8")).hexdigest()[:24]
        return os.path.join(BUNDLE_DIR, f"{safe}.json")

    @modal.fastapi_endpoint(method="POST", docs=False)
    async def extract(self, request: Request):
        expected = os.environ.get("OPENGOLF_AI_TOKEN", "").strip()
        if expected:
            auth = request.headers.get("authorization", "")
            supplied = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            if supplied != expected:
                raise HTTPException(status_code=403, detail="Forbidden")
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")

        osm_id = str(body.get("id") or "").strip()
        name = str(body.get("name") or osm_id).strip()
        bbox = body.get("bbox")
        boundary = body.get("boundary")
        if not osm_id or not isinstance(bbox, list) or len(bbox) < 4:
            raise HTTPException(status_code=400, detail="Expected {id, name, bbox: [s,w,n,e]}")

        # 1. Return permanently cached bundle in ~100ms if already extracted before.
        await volume.reload.aio()
        cpath = self._bundle_path(osm_id)
        if os.path.exists(cpath) and not body.get("force"):
            with open(cpath, "r", encoding="utf-8") as fh:
                bundle = json.load(fh)
            bundle.setdefault("_meta", {})["ai_cache"] = "hit"
            return bundle

        # 2. Run on-demand T4 GPU extraction.
        from ai_extractor.extract import extract_bundle_in_memory

        t0 = time.monotonic()
        try:
            bundle, _img, _mask, stats = extract_bundle_in_memory(
                osm_id=osm_id,
                name=name,
                bbox=(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])),
                boundary_geom=boundary if isinstance(boundary, dict) else None,
                model=self.model,
                device=self.device,
                gsd_m=0.6,
                tta=(self.device.type == "cuda"),
            )
        except LookupError as ex:
            raise HTTPException(status_code=404, detail=str(ex))
        except Exception as ex:
            raise HTTPException(status_code=502, detail=f"AI extraction failed: {ex.__class__.__name__}")

        bundle.setdefault("_meta", {}).update({
            "ai_cache": "miss",
            "ai_ms": int((time.monotonic() - t0) * 1000),
            "ai_provider": stats["provider"],
        })
        os.makedirs(BUNDLE_DIR, exist_ok=True)
        with open(cpath, "w", encoding="utf-8") as fh:
            json.dump(bundle, fh, separators=(",", ":"))
        await volume.commit.aio()
        return bundle


@app.cls(
    image=stats_image,
    cpu=0.25,
    memory=256,
    max_containers=1,
    scaledown_window=5,
    timeout=30,
    volumes={CACHE_ROOT: volume},
    secrets=[modal.Secret.from_name("opengolf-ai-secret")],
)
class StatsService:
    """Tiny PyTorch-free endpoint persisting OpenGolf /v1/stats across Render sleeps & redeploys."""

    @modal.fastapi_endpoint(method="POST", docs=False)
    async def sync(self, request: Request):
        import sys
        import tempfile

        if "/app" not in sys.path:
            sys.path.insert(0, "/app")
        from stats_store import empty_raw_stats, merge_stats_delta

        expected = os.environ.get("OPENGOLF_AI_TOKEN", "").strip()
        if expected:
            auth = request.headers.get("authorization", "")
            supplied = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            if supplied != expected:
                raise HTTPException(status_code=403, detail="Forbidden")

        try:
            body = await request.json()
        except Exception:
            body = {}
        delta = body.get("delta") if isinstance(body, dict) else None

        await volume.reload.aio()
        state = None
        if os.path.exists(STATS_PATH):
            try:
                with open(STATS_PATH, "r", encoding="utf-8") as fh:
                    state = json.load(fh)
            except (OSError, ValueError):
                state = None
        if not isinstance(state, dict) or "endpoints" not in state:
            state = empty_raw_stats()

        if isinstance(delta, dict) and (delta.get("endpoints") or delta.get("recent_issues")):
            merge_stats_delta(state, delta)
            os.makedirs(CACHE_ROOT, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=CACHE_ROOT, prefix=".stats_", suffix=".json")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(state, fh, separators=(",", ":"))
                os.replace(tmp, STATS_PATH)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            await volume.commit.aio()

        return state


@app.cls(
    image=stats_image,
    cpu=0.25,
    memory=256,
    scaledown_window=5,
    timeout=30,
    volumes={CACHE_ROOT: volume},
    secrets=[modal.Secret.from_name("opengolf-ai-secret")],
)
class PaidCourses:
    """Permanent home for courses bought by server/paid_courses.py, so each is only paid for once."""

    @modal.fastapi_endpoint(method="POST", docs=False)
    async def sync(self, request: Request):
        # Bought data must never be readable by outsiders, so unlike the other endpoints a token is required.
        expected = os.environ.get("OPENGOLF_AI_TOKEN", "").strip()
        auth = request.headers.get("authorization", "")
        supplied = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not expected or supplied != expected:
            raise HTTPException(status_code=403, detail="Forbidden")
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")
        op, osm_id, record = body.get("op"), str(body.get("id") or ""), body.get("record")
        if not osm_id or op not in ("get", "put") or (op == "put" and not isinstance(record, dict)):
            raise HTTPException(status_code=400, detail="Expected {op: get|put, id, record}")

        path = os.path.join(PAID_DIR, hashlib.sha256(osm_id.encode("utf-8")).hexdigest()[:24] + ".json")
        await volume.reload.aio()
        if op == "get":
            if not os.path.exists(path):
                return {"ok": True, "record": None}
            with open(path, "r", encoding="utf-8") as fh:
                return {"ok": True, "record": json.load(fh)}
        os.makedirs(PAID_DIR, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{time.monotonic_ns()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(record, fh, separators=(",", ":"))
        os.replace(tmp, path)
        await volume.commit.aio()
        return {"ok": True}
