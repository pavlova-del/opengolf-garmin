#!/usr/bin/env python3
"""
Train GolfUNet on the auto-generated OSM x NAIP dataset using Apple Silicon MPS / CUDA / CPU.

Features:
  - Feature-balanced 512x512 random crops (oversamples greens, bunkers, tees)
  - Geometric (flips, 90-deg rotations) + color/climate jitter (dry/lush turf generalization)
  - Focal + Soft Dice loss
  - Per-class validation IoU tracking & best checkpoint saving
"""
import argparse
import json
import os
import random
import time

import numpy as np
import torch
from PIL import Image
from torch.utils.data import DataLoader, Dataset

from ai_extractor.model import (
    CLASS_NAMES,
    IMAGENET_MEAN,
    IMAGENET_STD,
    NUM_CLASSES,
    FocalDiceLoss,
    GolfUNet,
    select_device,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CKPT_DIR = os.path.join(BASE_DIR, "checkpoints")


def normalize_rgb(rgb: np.ndarray) -> torch.Tensor:
    arr = rgb.astype(np.float32) / 255.0
    mean = np.array(IMAGENET_MEAN, dtype=np.float32)
    std = np.array(IMAGENET_STD, dtype=np.float32)
    arr = (arr - mean) / std
    return torch.from_numpy(arr.transpose(2, 0, 1))


class GolfCropDataset(Dataset):
    def __init__(self, records: list, crop_size: int = 512, samples_per_epoch: int = 256, augment: bool = True):
        self.crop_size = crop_size
        self.samples_per_epoch = samples_per_epoch
        self.augment = augment
        self.items = []
        for rec in records:
            rgb = np.asarray(Image.open(os.path.join(DATA_DIR, f"{rec['slug']}_rgb.png")).convert("RGB"), dtype=np.uint8)
            mask = np.asarray(Image.open(os.path.join(DATA_DIR, f"{rec['slug']}_mask.png")), dtype=np.uint8)
            # Precompute rare-feature pixel coordinates (green=2, tee=3, bunker=4) for balanced sampling
            rare_ys, rare_xs = np.where((mask == 2) | (mask == 3) | (mask == 4))
            fg_ys, fg_xs = np.where(mask > 0)
            self.items.append({
                "rgb": rgb,
                "mask": mask,
                "rare": (rare_ys, rare_xs),
                "fg": (fg_ys, fg_xs),
            })

    def __len__(self):
        return self.samples_per_epoch

    def _random_crop(self, item):
        rgb, mask = item["rgb"], item["mask"]
        h, w = mask.shape
        cs = self.crop_size

        # Pad if course image is smaller than crop_size
        if h < cs or w < cs:
            pad_h = max(0, cs - h)
            pad_w = max(0, cs - w)
            rgb = np.pad(rgb, ((0, pad_h), (0, pad_w), (0, 0)), mode="reflect")
            mask = np.pad(mask, ((0, pad_h), (0, pad_w)), mode="constant", constant_values=0)
            h, w = mask.shape

        r = random.random()
        if r < 0.55 and len(item["rare"][0]) > 0:
            idx = random.randrange(len(item["rare"][0]))
            cy = int(item["rare"][0][idx]) + random.randint(-cs // 3, cs // 3)
            cx = int(item["rare"][1][idx]) + random.randint(-cs // 3, cs // 3)
        elif r < 0.85 and len(item["fg"][0]) > 0:
            idx = random.randrange(len(item["fg"][0]))
            cy = int(item["fg"][0][idx]) + random.randint(-cs // 3, cs // 3)
            cx = int(item["fg"][1][idx]) + random.randint(-cs // 3, cs // 3)
        else:
            cy = random.randint(cs // 2, h - cs // 2)
            cx = random.randint(cs // 2, w - cs // 2)

        y0 = max(0, min(h - cs, cy - cs // 2))
        x0 = max(0, min(w - cs, cx - cs // 2))
        return rgb[y0:y0 + cs, x0:x0 + cs].copy(), mask[y0:y0 + cs, x0:x0 + cs].copy()

    def _augment(self, rgb: np.ndarray, mask: np.ndarray):
        # Random 90-degree rotations and flips (aerial imagery is rotation-invariant)
        k = random.randint(0, 3)
        if k:
            rgb = np.rot90(rgb, k).copy()
            mask = np.rot90(mask, k).copy()
        if random.random() < 0.5:
            rgb = np.fliplr(rgb).copy()
            mask = np.fliplr(mask).copy()
        if random.random() < 0.5:
            rgb = np.flipud(rgb).copy()
            mask = np.flipud(mask).copy()

        # Climate / exposure / seasonal turf color jitter
        if random.random() < 0.75:
            arr = rgb.astype(np.float32)
            # Brightness + contrast
            alpha = random.uniform(0.82, 1.18)
            beta = random.uniform(-16.0, 16.0)
            arr = arr * alpha + beta
            # Per-channel tint (simulates dry/dormant vs lush grass & sensor white balance)
            gains = np.array([random.uniform(0.90, 1.12), random.uniform(0.88, 1.10), random.uniform(0.88, 1.12)], dtype=np.float32)
            arr = arr * gains
            rgb = np.clip(arr, 0, 255).astype(np.uint8)
        return rgb, mask

    def __getitem__(self, idx):
        item = self.items[idx % len(self.items)] if not self.augment else random.choice(self.items)
        rgb, mask = self._random_crop(item)
        if self.augment:
            rgb, mask = self._augment(rgb, mask)
        return normalize_rgb(rgb), torch.from_numpy(mask.astype(np.int64))


@torch.no_grad()
def evaluate(model, val_records, device, crop_size=512):
    model.eval()
    inter = np.zeros(NUM_CLASSES, dtype=np.float64)
    union = np.zeros(NUM_CLASSES, dtype=np.float64)
    stride = crop_size - 64

    for rec in val_records:
        rgb = np.asarray(Image.open(os.path.join(DATA_DIR, f"{rec['slug']}_rgb.png")).convert("RGB"), dtype=np.uint8)
        mask = np.asarray(Image.open(os.path.join(DATA_DIR, f"{rec['slug']}_mask.png")), dtype=np.uint8)
        h, w = mask.shape
        probs = np.zeros((NUM_CLASSES, h, w), dtype=np.float32)
        counts = np.zeros((h, w), dtype=np.float32)

        ys = list(range(0, max(1, h - crop_size + 1), stride))
        xs = list(range(0, max(1, w - crop_size + 1), stride))
        if ys[-1] + crop_size < h:
            ys.append(max(0, h - crop_size))
        if xs[-1] + crop_size < w:
            xs.append(max(0, w - crop_size))

        for y0 in ys:
            for x0 in xs:
                tile = rgb[y0:y0 + crop_size, x0:x0 + crop_size]
                th, tw = tile.shape[:2]
                if th < crop_size or tw < crop_size:
                    tile = np.pad(tile, ((0, crop_size - th), (0, crop_size - tw), (0, 0)), mode="reflect")
                inp = normalize_rgb(tile).unsqueeze(0).to(device)
                p = torch.softmax(model(inp), dim=1)[0, :, :th, :tw].cpu().numpy()
                probs[:, y0:y0 + th, x0:x0 + tw] += p
                counts[y0:y0 + th, x0:x0 + tw] += 1.0

        pred = (probs / np.maximum(counts, 1.0)).argmax(axis=0)
        for c in range(NUM_CLASSES):
            p_c = pred == c
            t_c = mask == c
            inter[c] += np.logical_and(p_c, t_c).sum()
            union[c] += np.logical_or(p_c, t_c).sum()

    ious = {CLASS_NAMES[c]: (float(inter[c] / union[c]) if union[c] > 0 else 0.0) for c in range(NUM_CLASSES)}
    fg_miou = float(np.mean([ious[CLASS_NAMES[c]] for c in range(1, NUM_CLASSES)]))
    return fg_miou, ious


def train(epochs: int = 18, batch_size: int = 8, crops_per_epoch: int = 240, lr: float = 3e-4):
    manifest_path = os.path.join(DATA_DIR, "manifest.json")
    records = json.load(open(manifest_path))
    if len(records) < 4:
        raise RuntimeError(f"Need at least 4 courses in {manifest_path}; run dataset.py first.")

    random.seed(42)
    shuffled = list(records)
    random.shuffle(shuffled)
    n_val = max(2, len(shuffled) // 5)
    val_records = shuffled[:n_val]
    train_records = shuffled[n_val:]
    print(f"Training on {len(train_records)} courses, validating on {len(val_records)} courses ({[r['name'] for r in val_records]})")

    device = select_device()
    print(f"Device: {device}")

    ds = GolfCropDataset(train_records, crop_size=512, samples_per_epoch=crops_per_epoch, augment=True)
    loader = DataLoader(ds, batch_size=batch_size, shuffle=True, num_workers=0, drop_last=True)

    model = GolfUNet(num_classes=NUM_CLASSES, pretrained=True).to(device)
    criterion = FocalDiceLoss().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs, eta_min=lr * 0.05)

    os.makedirs(CKPT_DIR, exist_ok=True)
    ckpt_path = os.path.join(CKPT_DIR, "golf_unet.pt")
    best_miou = -1.0

    for ep in range(1, epochs + 1):
        t0 = time.monotonic()
        model.train()
        total_loss = 0.0
        for x, y in loader:
            x, y = x.to(device), y.to(device)
            optimizer.zero_grad(set_to_none=True)
            logits = model(x)
            loss = criterion(logits, y)
            loss.backward()
            optimizer.step()
            total_loss += float(loss.item())
        scheduler.step()
        avg_loss = total_loss / max(1, len(loader))
        dt = time.monotonic() - t0

        if ep % 3 == 0 or ep == epochs:
            fg_miou, ious = evaluate(model, val_records, device)
            iou_str = " ".join(f"{k[:3]}={v:.2f}" for k, v in ious.items() if k != "background")
            marker = ""
            if fg_miou > best_miou:
                best_miou = fg_miou
                torch.save({
                    "model_state": model.state_dict(),
                    "classes": CLASS_NAMES,
                    "fg_miou": fg_miou,
                    "ious": ious,
                    "train_courses": len(train_records),
                }, ckpt_path)
                marker = " *BEST*"
            print(f"Epoch {ep:2d}/{epochs}  loss={avg_loss:.4f}  val_fg_mIoU={fg_miou:.3f} ({iou_str})  [{dt:.1f}s]{marker}", flush=True)
        else:
            print(f"Epoch {ep:2d}/{epochs}  loss={avg_loss:.4f}  [{dt:.1f}s]", flush=True)

    print(f"\nSaved best checkpoint to {ckpt_path} (val_fg_mIoU={best_miou:.3f})")


def main():
    ap = argparse.ArgumentParser(description="Train GolfUNet segmentation model")
    ap.add_argument("--epochs", type=int, default=18)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--crops-per-epoch", type=int, default=240)
    ap.add_argument("--lr", type=float, default=3e-4)
    args = ap.parse_args()
    train(epochs=args.epochs, batch_size=args.batch_size, crops_per_epoch=args.crops_per_epoch, lr=args.lr)


if __name__ == "__main__":
    main()
