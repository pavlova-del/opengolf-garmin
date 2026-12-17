#!/usr/bin/env python3
"""
Compact 6-class semantic segmentation model for satellite golf-course extraction.

Classes:
  0: background (rough, trees, roads, buildings)
  1: fairway
  2: green
  3: tee
  4: bunker
  5: water

Uses a pretrained ResNet34 encoder + lightweight U-Net decoder (~24M params),
taking 3-channel RGB normalized to ImageNet stats so one single checkpoint
works identically across US NAIP, EU/AU open orthophotos, and 50cm Pleiades.
"""
import torch
import torch.nn as nn
import torch.nn.functional as F
import torchvision.models as models

CLASS_NAMES = ["background", "fairway", "green", "tee", "bunker", "water"]
NUM_CLASSES = len(CLASS_NAMES)

# RGB visualization palette for QA overlays
CLASS_COLORS = {
    0: (0, 0, 0),
    1: (46, 175, 78),     # fairway: medium turf green
    2: (102, 255, 118),   # green: bright putting green
    3: (210, 218, 226),   # tee: crisp light silver
    4: (250, 232, 130),   # bunker: sand yellow
    5: (56, 152, 255),    # water: bright blue
}

IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)


class UpBlock(nn.Module):
    def __init__(self, in_ch: int, skip_ch: int, out_ch: int):
        super().__init__()
        self.conv = nn.Sequential(
            nn.Conv2d(in_ch + skip_ch, out_ch, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(out_ch),
            nn.ReLU(inplace=True),
            nn.Conv2d(out_ch, out_ch, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(out_ch),
            nn.ReLU(inplace=True),
        )

    def forward(self, x: torch.Tensor, skip: torch.Tensor) -> torch.Tensor:
        x = F.interpolate(x, size=skip.shape[-2:], mode="bilinear", align_corners=False)
        return self.conv(torch.cat([x, skip], dim=1))


class GolfUNet(nn.Module):
    def __init__(self, num_classes: int = NUM_CLASSES, pretrained: bool = True):
        super().__init__()
        weights = models.ResNet34_Weights.DEFAULT if pretrained else None
        enc = models.resnet34(weights=weights)

        self.stem = nn.Sequential(enc.conv1, enc.bn1, enc.relu)  # 64, H/2
        self.pool = enc.maxpool                                  # 64, H/4
        self.enc1 = enc.layer1                                   # 64, H/4
        self.enc2 = enc.layer2                                   # 128, H/8
        self.enc3 = enc.layer3                                   # 256, H/16
        self.enc4 = enc.layer4                                   # 512, H/32

        self.up4 = UpBlock(512, 256, 256)
        self.up3 = UpBlock(256, 128, 128)
        self.up2 = UpBlock(128, 64, 64)
        self.up1 = UpBlock(64, 64, 48)
        self.head = nn.Sequential(
            nn.Conv2d(48, 32, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(32),
            nn.ReLU(inplace=True),
            nn.Conv2d(32, num_classes, kernel_size=1),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h, w = x.shape[-2:]
        s0 = self.stem(x)
        s1 = self.enc1(self.pool(s0))
        s2 = self.enc2(s1)
        s3 = self.enc3(s2)
        s4 = self.enc4(s3)

        d = self.up4(s4, s3)
        d = self.up3(d, s2)
        d = self.up2(d, s1)
        d = self.up1(d, s0)
        d = F.interpolate(d, size=(h, w), mode="bilinear", align_corners=False)
        return self.head(d)


class FocalDiceLoss(nn.Module):
    """Weighted Focal + Soft Multi-Class Dice loss for imbalanced golf features."""

    def __init__(self, class_weights=None, gamma: float = 1.5, dice_weight: float = 0.6):
        super().__init__()
        if class_weights is None:
            # Upweight small high-value targets (green, tee, bunker) relative to background
            class_weights = [0.35, 1.0, 2.6, 2.6, 2.2, 1.3]
        self.register_buffer("weights", torch.tensor(class_weights, dtype=torch.float32))
        self.gamma = gamma
        self.dice_weight = dice_weight

    def forward(self, logits: torch.Tensor, targets: torch.Tensor) -> torch.Tensor:
        ce = F.cross_entropy(logits, targets, weight=self.weights, reduction="none")
        pt = torch.exp(-F.cross_entropy(logits, targets, reduction="none"))
        focal = (((1.0 - pt) ** self.gamma) * ce).mean()

        probs = F.softmax(logits, dim=1)
        one_hot = F.one_hot(targets, num_classes=logits.shape[1]).permute(0, 3, 1, 2).float()
        # Foreground classes 1..5 for Dice so small greens/bunkers/tees get crisp masks
        probs_fg = probs[:, 1:]
        target_fg = one_hot[:, 1:]
        inter = (probs_fg * target_fg).sum(dim=(0, 2, 3))
        denom = probs_fg.sum(dim=(0, 2, 3)) + target_fg.sum(dim=(0, 2, 3))
        present = (target_fg.sum(dim=(0, 2, 3)) > 0).float()
        dice_per_cls = (2.0 * inter + 1.0) / (denom + 1.0)
        dice_loss = 1.0 - (dice_per_cls * present).sum() / present.sum().clamp(min=1.0)

        return (1.0 - self.dice_weight) * focal + self.dice_weight * dice_loss


def select_device() -> torch.device:
    if torch.cuda.is_available():
        return torch.device("cuda")
    if torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")
