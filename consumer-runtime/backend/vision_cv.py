"""Scale-, Zoom-, and Shift-Invariant Computer Vision Localization Engine (RTX 5070 Ti CUDA + Torch/SciPy).

Replaces rigid 1280x720 pixel coordinates and narrow ROIs with modern visual analysis:
  1. Adaptive Active-Canvas Segmentation: discovers actual rendered game bounds inside arbitrarily
     resized, stretched, or asymmetrically letterboxed Win32 client frames.
  2. GPU Multi-Scale 6-Channel Steerable Feature Pyramid (`F.conv2d` on CUDA): searches across wide
     scale ratios [0.55x .. 1.50x] using normalized luminance contrast, oriented Sobel gradients
     (Gx, Gy), edge magnitude, and illumination-invariant opponent chroma (R-G, (R+G)/2 - B)
     with parabolic sub-pixel refinement and Keypoint Similarity RANSAC verification.
  3. Foreground Modal & Interactive Pill Segmentation: extracts dimmed-background modal dialogs and
     highlighted action pills via connected-component morphology anywhere on screen.
  4. RANSAC Visual Affine Calibration: estimates continuous scale + translation (sx, sy, tx, ty)
     from visually grounded landmarks rather than trusting hardcoded pixel points.
  5. In-Game Board Visual Locator: segments hero hand tile strips via ivory-tile chroma + vertical
     edge periodicity + tsumogiri gap detection, and localizes action pills (`吃/碰/槓/立直/榮/跳過`)
     directly in live client pixels.
"""

from __future__ import annotations

from backend.service_health import faults

from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import math
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore[assignment]
try:
    from scipy import ndimage
except ImportError:
    ndimage = None  # type: ignore[assignment]

try:
    import torch
    import torch.nn.functional as F

    _HAS_TORCH = True
except Exception:  # pragma: no cover
    torch = None  # type: ignore[assignment]
    F = None  # type: ignore[assignment]
    _HAS_TORCH = False


_GPU_DEVICE_LOCK = threading.Lock()
_CACHED_TORCH_DEVICE: Optional[Any] = None
_CUDA_CACHE_LOCK = threading.Lock()
_FRAME_FEAT_CACHE: "OrderedDict[Tuple[Any, ...], Tuple[Any, ...]]" = OrderedDict()
_TPL_PYRAMID_CACHE: "OrderedDict[Tuple[Any, ...], Tuple[Any, ...]]" = OrderedDict()


def get_compute_device() -> Optional[Any]:
    """Return PyTorch CUDA device when available (RTX 5070 Ti), otherwise CPU Tensor device."""
    global _CACHED_TORCH_DEVICE
    if not _HAS_TORCH or torch is None:
        return None
    with _GPU_DEVICE_LOCK:
        if _CACHED_TORCH_DEVICE is not None:
            return _CACHED_TORCH_DEVICE
        try:
            if torch.cuda.is_available():
                dev = torch.device("cuda:0")
                # Smoke-check kernel execution cleanly once
                _ = torch.zeros((1, 1, 2, 2), device=dev).sum().item()
                _CACHED_TORCH_DEVICE = dev
                return dev
        except Exception as exc:
            faults.record("vision.compute_fallback", exc)
        _CACHED_TORCH_DEVICE = torch.device("cpu")
        return _CACHED_TORCH_DEVICE


@dataclass
class CVMatchResult:
    """Visually grounded multi-scale match in raw image pixel coordinates."""

    x: float
    y: float
    score: float
    scale: float
    bbox: Tuple[int, int, int, int]  # (x, y, w, h)
    method: str
    inliers: int = 0

    @property
    def center(self) -> Tuple[float, float]:
        return (self.x, self.y)


@dataclass
class VisualAffineCalibration:
    """Scale-and-offset affine mapping from canonical 1280x720 space -> actual image pixels."""

    scale_x: float = 1.0
    scale_y: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    inliers: int = 0
    residual_px: float = 0.0
    valid: bool = False

    def map_point(self, vx: float, vy: float) -> Tuple[float, float]:
        return (self.scale_x * float(vx) + self.offset_x, self.scale_y * float(vy) + self.offset_y)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scale_x": round(self.scale_x, 4),
            "scale_y": round(self.scale_y, 4),
            "offset_x": round(self.offset_x, 2),
            "offset_y": round(self.offset_y, 2),
            "inliers": int(self.inliers),
            "residual_px": round(self.residual_px, 2),
            "valid": bool(self.valid),
        }


@dataclass
class PillCandidate:
    """Visually segmented glowing UI pill / button contour in frame pixel coordinates."""

    cx: float
    cy: float
    bbox: Tuple[int, int, int, int]  # (x, y, w, h)
    kind: str  # "gold" | "cyan" | "crimson" | "neutral"
    area: int
    fill_ratio: float
    score: float


@dataclass
class HandVisualGeometry:
    """Detected hero hand tile strip & individual tile centers directly from pixels."""

    band_y0: int
    band_y1: int
    hand_cy: float
    tile_pitch: float
    tile_width: float
    base_centers: List[Tuple[float, float]] = field(default_factory=list)
    tsumo_center: Optional[Tuple[float, float]] = None
    has_tsumo_gap: bool = False
    confidence: float = 0.0
    method: str = "edge_ivory_autocorr"
    observed_span: float = 0.0  # measured before truncating to the protocol hand count
    measured_pitch: bool = False

    def meld_confidence(self,n,frame_width):
        if n!=len(self.base_centers) or abs(self.observed_span-n)>.55:
            return 0.
        if self.confidence>=.85: return self.confidence
        # A short row contributes little to whole-frame brightness. Require
        # independent pitch evidence, a left anchor and normal tile proportions.
        if (2<=n<=5 and self.measured_pitch and abs(self.observed_span-n)<.18
                and .52<self.tile_pitch/max(1,self.band_y1-self.band_y0)<.82
                and .07*frame_width<self.base_centers[0][0]<.26*frame_width
                and .035*frame_width<self.tile_pitch<.065*frame_width):
            return min(.88,1-abs(self.observed_span-n)/n)
        return self.confidence

    def to_dict(self) -> Dict[str, Any]:
        return {
            "band_y0": int(self.band_y0),
            "band_y1": int(self.band_y1),
            "hand_cy": round(self.hand_cy, 1),
            "tile_pitch": round(self.tile_pitch, 2),
            "tile_width": round(self.tile_width, 2),
            "base_count": len(self.base_centers),
            "observed_span": round(self.observed_span,2),
            "has_tsumo_gap": bool(self.has_tsumo_gap),
            "tsumo_center": [round(self.tsumo_center[0], 1), round(self.tsumo_center[1], 1)] if self.tsumo_center else None,
            "confidence": round(self.confidence, 3),
            "method": self.method,
        }


# ---------------------------------------------------------------- 1. Adaptive Viewport Boundary Detection


def detect_active_viewport_bounds(
    client_rgb: np.ndarray,
    *,
    min_margin_frac: float = 0.025,
) -> Optional[Tuple[int, int, int, int]]:
    """Detect active rendered game content bounds `(x0, y0, x1, y1)` inside Win32 client pixels.

    Only trims clear matte letterbox / pillarbox / dark border margins where spatial variance and
    edge gradient energy are negligible; returns `None` when the frame fills the whole client area
    or looks nearly uniform (preserving unit test synthetic canvases).
    """
    if client_rgb.ndim != 3 or client_rgb.shape[0] < 64 or client_rgb.shape[1] < 64:
        return None
    h, w = int(client_rgb.shape[0]), int(client_rgb.shape[1])

    # Downsample slightly for fast robust edge/std profiling (~0.5ms)
    step = max(1, min(h, w) // 180)
    sub = client_rgb[::step, ::step, :3].astype(np.float32)
    luma = 0.299 * sub[:, :, 0] + 0.587 * sub[:, :, 1] + 0.114 * sub[:, :, 2]
    if float(luma.std()) < 4.0:
        return None

    gx = np.abs(np.diff(luma, axis=1, prepend=luma[:, :1]))
    gy = np.abs(np.diff(luma, axis=0, prepend=luma[:1, :]))
    grad = gx + gy

    # Per-row and per-column gradient energy + variation
    row_energy = grad.mean(axis=1) + 0.35 * luma.std(axis=1)
    col_energy = grad.mean(axis=0) + 0.35 * luma.std(axis=0)

    # Interior 50% energy sets baseline so dark atmospheric scenes aren't clipped aggressively
    rs, cs = row_energy.shape[0], col_energy.shape[0]
    core_row = float(np.median(row_energy[rs // 4 : (3 * rs) // 4]))
    core_col = float(np.median(col_energy[cs // 4 : (3 * cs) // 4]))
    if core_row < 3.0 or core_col < 3.0:
        return None

    # A true letterbox/pillarbox border has virtually zero edge energy and dark uniform luminance
    row_mean_luma = luma.mean(axis=1)
    col_mean_luma = luma.mean(axis=0)

    row_dark_flat = (row_energy < max(1.2, core_row * 0.06)) & (row_mean_luma < 26.0) & (luma.max(axis=1) < 48.0)
    col_dark_flat = (col_energy < max(1.2, core_col * 0.06)) & (col_mean_luma < 26.0) & (luma.max(axis=0) < 48.0)

    def _contiguous_edges(is_border: np.ndarray, total_px: int, sub_step: int) -> Tuple[int, int]:
        top_sub = 0
        n = int(is_border.shape[0])
        while top_sub < n // 3 and bool(is_border[top_sub]):
            top_sub += 1
        bot_sub = n
        while bot_sub > (2 * n) // 3 and bool(is_border[bot_sub - 1]):
            bot_sub -= 1
        p0 = min(total_px - 32, top_sub * sub_step)
        p1 = max(p0 + 32, min(total_px, bot_sub * sub_step))
        return (p0, p1)

    y0, y1 = _contiguous_edges(row_dark_flat, h, step)
    x0, x1 = _contiguous_edges(col_dark_flat, w, step)

    trimmed_frac_y = ((y0 + (h - y1)) / float(max(1, h)))
    trimmed_frac_x = ((x0 + (w - x1)) / float(max(1, w)))
    if trimmed_frac_x < min_margin_frac and trimmed_frac_y < min_margin_frac:
        return None
    if (x1 - x0) < int(0.45 * w) or (y1 - y0) < int(0.45 * h):
        return None
    return (x0, y0, x1, y1)


# ---------------------------------------------------------------- 2. 6-Channel GPU Steerable Feature Pyramid


def _extract_steerable_features_torch(
    rgb_tensor: "torch.Tensor",  # [1, 3, H, W], float32 in [0, 255]
) -> "torch.Tensor":
    """Extract 6 scale- and brightness-tolerant feature channels `[1, 6, H, W]`."""
    norm_rgb = rgb_tensor / 255.0
    r = norm_rgb[:, 0:1]
    g = norm_rgb[:, 1:2]
    b = norm_rgb[:, 2:3]
    luma = 0.299 * r + 0.587 * g + 0.114 * b

    # Anti-aliased oriented Sobel gradients (mild box smoothing eliminates subpixel resample ringing)
    luma_sm = F.avg_pool2d(F.pad(luma, (1, 1, 1, 1), mode="replicate"), kernel_size=3, stride=1)
    kx = torch.tensor(
        [[-1.0, 0.0, 1.0], [-2.0, 0.0, 2.0], [-1.0, 0.0, 1.0]],
        dtype=luma.dtype,
        device=luma.device,
    ).view(1, 1, 3, 3) / 4.0
    ky = kx.transpose(-1, -2).contiguous()
    gx = F.conv2d(luma_sm, kx, padding=1)
    gy = F.conv2d(luma_sm, ky, padding=1)
    gmag = torch.sqrt(gx * gx + gy * gy + 1e-6)

    # Illumination-invariant opponent color + balanced structural luma
    rg = (r - g) * 1.4
    yb = (0.5 * (r + g) - b) * 1.4

    feats = torch.cat([luma, gx, gy, gmag, rg, yb], dim=1)
    return feats


def _zncc_correlation_map(
    frame_feats: "torch.Tensor",  # [1, C, FH, FW]
    tpl_feats: "torch.Tensor",    # [1, C, TH, TW]
    *,
    stride: int = 1,
    use_channels: Sequence[int] = (0, 1, 2, 3, 4, 5),
    min_rel_energy: float = 0.22,
) -> Optional["torch.Tensor"]:
    """Compute exact flat-patch-safe Cosine/ZNCC correlation map `[OH, OW]` on GPU/Torch."""
    fh, fw = int(frame_feats.shape[-2]), int(frame_feats.shape[-1])
    th, tw = int(tpl_feats.shape[-2]), int(tpl_feats.shape[-1])
    if th >= fh or tw >= fw or th < 5 or tw < 5:
        return None

    sel = list(use_channels)
    ff = frame_feats[:, sel]
    tf = tpl_feats[:, sel]

    # Pre-center frame channels globally to prevent float32 catastrophic cancellation on matte borders
    ff = ff - ff.mean(dim=(-2, -1), keepdim=True)
    tf_zm = tf - tf.mean(dim=(-2, -1), keepdim=True)
    t_norm = float(torch.linalg.norm(tf_zm).item())
    if t_norm < 1e-4:
        return None
    tf_unit = tf_zm / t_norm

    area = float(th * tw)
    st = max(1, int(stride))
    numer = F.conv2d(ff, tf_unit, stride=st).squeeze(0).squeeze(0)

    ones_k = torch.ones((len(sel), 1, th, tw), dtype=ff.dtype, device=ff.device)
    patch_sum = F.conv2d(ff, ones_k, stride=st, groups=len(sel))
    patch_sq = F.conv2d(ff * ff, ones_k, stride=st, groups=len(sel))
    var_sum = (patch_sq - (patch_sum * patch_sum) / area).sum(dim=1).squeeze(0)

    # Suppress flat matte backgrounds & uniform border quantization noise
    min_var = max(1e-4, (min_rel_energy * t_norm) ** 2)
    valid_mask = var_sum >= min_var
    denom = torch.sqrt(torch.clamp(var_sum, min=min_var))
    score_map = torch.clamp(numer / denom, min=-1.0, max=0.999)
    return torch.where(valid_mask, score_map, torch.full_like(score_map, -1.0))


def _gpu_pyramid_correlate_single_scale(
    frame_feats: "torch.Tensor",  # [1, C, FH, FW]
    tpl_feats: "torch.Tensor",    # [1, C, TH, TW]
    *,
    stride: int = 2,
    use_channels: Sequence[int] = (0, 1, 2, 3, 4, 5),
) -> Tuple[float, int, int]:
    """Return `(best_score, x_px, y_px)` from `_zncc_correlation_map`."""
    score_map = _zncc_correlation_map(frame_feats, tpl_feats, stride=stride, use_channels=use_channels)
    if score_map is None or score_map.numel() == 0:
        return (-1.0, 0, 0)
    flat_idx = int(torch.argmax(score_map).item())
    ow = int(score_map.shape[1])
    iy = flat_idx // ow
    ix = flat_idx % ow
    return (float(score_map[iy, ix].item()), ix * max(1, int(stride)), iy * max(1, int(stride)))


def _subpixel_refine_peak(score_patch_3x3: np.ndarray, px: int, py: int) -> Tuple[float, float]:
    """2D quadratic subpixel interpolation around integer peak `(px, py)`."""
    if score_patch_3x3.shape != (3, 3):
        return (float(px), float(py))
    s = score_patch_3x3.astype(np.float64)
    dx_denom = 2.0 * (s[1, 0] - 2.0 * s[1, 1] + s[1, 2])
    dy_denom = 2.0 * (s[0, 1] - 2.0 * s[1, 1] + s[2, 1])
    dx = 0.0 if abs(dx_denom) < 1e-8 else max(-0.5, min(0.5, (s[1, 0] - s[1, 2]) / dx_denom))
    dy = 0.0 if abs(dy_denom) < 1e-8 else max(-0.5, min(0.5, (s[0, 1] - s[2, 1]) / dy_denom))
    return (float(px) + dx, float(py) + dy)


def _ransac_keypoint_verify(
    patch_rgb: np.ndarray,
    tpl_rgb: np.ndarray,
    *,
    max_kp: int = 48,
) -> Tuple[int, float]:
    """Scale-rescaled local corner descriptor matching + 2D translation RANSAC verification."""
    if patch_rgb.ndim != 3 or tpl_rgb.ndim != 3:
        return (0, 0.0)
    ph, pw = int(patch_rgb.shape[0]), int(patch_rgb.shape[1])
    th, tw = int(tpl_rgb.shape[0]), int(tpl_rgb.shape[1])
    if ph < 16 or pw < 16 or th < 16 or tw < 16:
        return (0, 0.0)

    # Resize patch to template dimensions to verify geometric layout correspondence at matched scale
    if (ph, pw) != (th, tw):
        patch_aligned = np.asarray(
            Image.fromarray(patch_rgb, mode="RGB").resize((tw, th), Image.Resampling.BILINEAR),
            dtype=np.float32,
        )
    else:
        patch_aligned = patch_rgb.astype(np.float32)

    p_luma = 0.299 * patch_aligned[:, :, 0] + 0.587 * patch_aligned[:, :, 1] + 0.114 * patch_aligned[:, :, 2]
    t_luma = 0.299 * tpl_rgb[:, :, 0] + 0.587 * tpl_rgb[:, :, 1] + 0.114 * tpl_rgb[:, :, 2]

    def _extract_kps(img: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        gx = np.diff(img, axis=1, prepend=img[:, :1])
        gy = np.diff(img, axis=0, prepend=img[:1, :])
        ixx = ndimage.uniform_filter(gx * gx, size=5)
        iyy = ndimage.uniform_filter(gy * gy, size=5)
        ixy = ndimage.uniform_filter(gx * gy, size=5)
        # Shi-Tomasi cornerness approximation via trace/det
        det = ixx * iyy - ixy * ixy
        tr = ixx + iyy + 1e-6
        resp = det - 0.04 * (tr * tr)
        resp[:5, :] = 0.0
        resp[-5:, :] = 0.0
        resp[:, :5] = 0.0
        resp[:, -5:] = 0.0
        local_max = (resp == ndimage.maximum_filter(resp, size=5)) & (resp > float(np.percentile(resp, 80)) + 1e-3)
        ys, xs = np.nonzero(local_max)
        if xs.size == 0:
            return (np.zeros((0, 2), dtype=np.float32), np.zeros((0, 81), dtype=np.float32))
        vals = resp[ys, xs]
        order = np.argsort(vals)[::-1][:max_kp]
        xs, ys = xs[order], ys[order]
        descs: List[np.ndarray] = []
        pts: List[Tuple[float, float]] = []
        for x, y in zip(xs, ys):
            p = img[y - 4 : y + 5, x - 4 : x + 5]
            if p.shape != (9, 9):
                continue
            v = p.reshape(-1).astype(np.float32)
            v = v - float(v.mean())
            n = float(np.linalg.norm(v))
            if n < 1e-4:
                continue
            descs.append(v / n)
            pts.append((float(x), float(y)))
        if not pts:
            return (np.zeros((0, 2), dtype=np.float32), np.zeros((0, 81), dtype=np.float32))
        return (np.asarray(pts, dtype=np.float32), np.vstack(descs))

    t_pts, t_desc = _extract_kps(t_luma)
    p_pts, p_desc = _extract_kps(p_luma)
    if len(t_pts) < 4 or len(p_pts) < 4:
        return (0, 0.0)

    sim = t_desc @ p_desc.T  # [Nt, Np]
    matches: List[Tuple[float, float]] = []
    for i in range(sim.shape[0]):
        row = sim[i]
        j = int(np.argmax(row))
        if float(row[j]) >= 0.72:
            matches.append((p_pts[j, 0] - t_pts[i, 0], p_pts[j, 1] - t_pts[i, 1]))
    if len(matches) < 3:
        return (len(matches), 0.0)

    disp = np.asarray(matches, dtype=np.float32)
    best_inl = 0
    thresh = max(3.5, 0.06 * max(tw, th))
    for i in range(len(disp)):
        d = np.linalg.norm(disp - disp[i], axis=1)
        inl = int((d <= thresh).sum())
        if inl > best_inl:
            best_inl = inl
    return (best_inl, best_inl / float(max(1, len(t_pts))))


DEFAULT_WIDE_SCALES: Tuple[float, ...] = (
    0.58, 0.63, 0.68, 0.74, 0.80, 0.86, 0.93, 1.0, 1.06, 1.14, 1.23, 1.32, 1.44,
)


def gpu_multiscale_feature_match(
    frame_rgb: np.ndarray,
    template_rgb: np.ndarray,
    *,
    roi: Optional[Tuple[int, int, int, int]] = None,
    scales: Sequence[float] = DEFAULT_WIDE_SCALES,
    threshold: float = 0.76,
    allow_global_fallback: bool = True,
    verify_keypoints: bool = False,
) -> Optional[CVMatchResult]:
    """Scale-invariant GPU 6-channel Steerable + RGB ZNCC Pyramid search over `frame_rgb`.

    Searches `roi` first (if provided); when no match meets `threshold` and `allow_global_fallback`
    is True, searches the ENTIRE frame across `scales` (`[0.58x .. 1.44x]`) on RTX 5070 Ti CUDA
    with Top-K NMS candidate refinement so zoom/shrink/pan shifts never lose the UI element.
    """
    if frame_rgb.ndim != 3 or template_rgb.ndim != 3 or not _HAS_TORCH or torch is None:
        return None
    fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])
    th0, tw0 = int(template_rgb.shape[0]), int(template_rgb.shape[1])
    if fh < 16 or fw < 16 or th0 < 8 or tw0 < 8:
        return None

    dev = get_compute_device()
    if dev is None:
        return None

    with torch.no_grad():
        # Reuse pre-uploaded CUDA/Torch descriptors across all template matches on the same frame
        f_sig = hashlib.blake2b(frame_rgb[::12, ::12, :3].tobytes(), digest_size=12).hexdigest()
        f_key = (str(dev), fh, fw, f_sig)
        with _CUDA_CACHE_LOCK:
            f_cached = _FRAME_FEAT_CACHE.get(f_key)
            if f_cached is not None:
                _FRAME_FEAT_CACHE.move_to_end(f_key)
        if f_cached is not None:
            full_feats, full_rgb_n, full_feats_half, full_rgb_half = f_cached
        else:
            full_t = torch.from_numpy(frame_rgb[:, :, :3].astype(np.float32)).permute(2, 0, 1).unsqueeze(0).to(dev)
            full_rgb_n = full_t / 255.0
            full_feats = _extract_steerable_features_torch(full_t)
            full_rgb_half = F.avg_pool2d(full_rgb_n, kernel_size=2, stride=2)
            full_feats_half = _extract_steerable_features_torch(full_rgb_half * 255.0)
            with _CUDA_CACHE_LOCK:
                _FRAME_FEAT_CACHE[f_key] = (full_feats, full_rgb_n, full_feats_half, full_rgb_half)
                while len(_FRAME_FEAT_CACHE) > 4:
                    _FRAME_FEAT_CACHE.popitem(last=False)

        tpl_sig = hashlib.blake2b(template_rgb.tobytes(), digest_size=12).hexdigest()
        tpl_cache_key = (str(dev), th0, tw0, tpl_sig)
        with _CUDA_CACHE_LOCK:
            tpl_pyramid = _TPL_PYRAMID_CACHE.get(tpl_cache_key)
            if tpl_pyramid is None:
                tpl_pyramid = {}
                _TPL_PYRAMID_CACHE[tpl_cache_key] = tpl_pyramid
                while len(_TPL_PYRAMID_CACHE) > 36:
                    _TPL_PYRAMID_CACHE.popitem(last=False)
            else:
                _TPL_PYRAMID_CACHE.move_to_end(tpl_cache_key)

        tpl_base_t: Optional["torch.Tensor"] = None

        def _get_scaled_tpl(sc: float) -> Optional[Tuple["torch.Tensor", "torch.Tensor", "torch.Tensor", "torch.Tensor", int, int]]:
            nonlocal tpl_base_t
            tw = max(8, int(round(tw0 * sc)))
            th = max(8, int(round(th0 * sc)))
            if tw >= fw or th >= fh:
                return None
            with _CUDA_CACHE_LOCK:
                entry = tpl_pyramid.get(sc)
            if entry is None:
                if tpl_base_t is None:
                    tpl_base_t = torch.from_numpy(template_rgb[:, :, :3].astype(np.float32)).permute(2, 0, 1).unsqueeze(0).to(dev)
                scaled_rgb = F.interpolate(tpl_base_t, size=(th, tw), mode="bilinear", align_corners=False)
                scaled_feats = _extract_steerable_features_torch(scaled_rgb)
                scaled_rgb_n = scaled_rgb / 255.0
                trgb_c = F.avg_pool2d(scaled_rgb_n, kernel_size=2, stride=2)
                tf_c = _extract_steerable_features_torch(trgb_c * 255.0)
                entry = (scaled_feats, scaled_rgb_n, tf_c, trgb_c, tw, th)
                with _CUDA_CACHE_LOCK:
                    tpl_pyramid[sc] = entry
            return entry

        def _search_region(
            rx0: int, ry0: int, rx1: int, ry1: int, is_global: bool,
        ) -> Optional[CVMatchResult]:
            rw = rx1 - rx0
            rh = ry1 - ry0
            if rw < 12 or rh < 12:
                return None

            sub_feats = full_feats[:, :, ry0:ry1, rx0:rx1]
            sub_rgb = full_rgb_n[:, :, ry0:ry1, rx0:rx1]
            use_half = (rw * rh) >= 220_000
            if use_half:
                c_rx0, c_ry0 = rx0 // 2, ry0 // 2
                c_rx1 = min(int(full_rgb_half.shape[-1]), max(c_rx0 + 8, rx1 // 2))
                c_ry1 = min(int(full_rgb_half.shape[-2]), max(c_ry0 + 8, ry1 // 2))
                c_sub_feats = full_feats_half[:, :, c_ry0:c_ry1, c_rx0:c_rx1]
                c_sub_rgb = full_rgb_half[:, :, c_ry0:c_ry1, c_rx0:c_rx1]
                coarse_stride = 1
                scale_mul = 2
            else:
                c_sub_feats = sub_feats
                c_sub_rgb = sub_rgb
                coarse_stride = 2
                scale_mul = 1

            best_score = -1.0
            best_res: Optional[CVMatchResult] = None

            cand_peaks: List[Tuple[float, float, int, int, int, int]] = []
            for sc in scales:
                entry = _get_scaled_tpl(float(sc))
                if entry is None:
                    continue
                tf_full, trgb_full, tf_c, trgb_c, tw, th = entry
                if tw >= rw or th >= rh:
                    continue
                if use_half:
                    m_feat = _zncc_correlation_map(c_sub_feats, tf_c, stride=coarse_stride)
                    m_rgb = _zncc_correlation_map(c_sub_rgb, trgb_c, stride=coarse_stride, use_channels=(0, 1, 2))
                else:
                    m_feat = _zncc_correlation_map(c_sub_feats, tf_full, stride=coarse_stride)
                    m_rgb = _zncc_correlation_map(c_sub_rgb, trgb_full, stride=coarse_stride, use_channels=(0, 1, 2))

                if m_feat is None and m_rgb is None:
                    continue
                if m_feat is not None and m_rgb is not None and m_rgb.shape == m_feat.shape:
                    m_joint = torch.maximum(0.55 * m_rgb + 0.45 * m_feat, 0.80 * m_rgb + 0.20 * m_feat)
                else:
                    m_joint = m_rgb if m_rgb is not None else m_feat

                # Extract top peak without excessive .item() sync barriers; check 2nd NMS peak only if 1st qualified
                oh_c, ow_c = int(m_joint.shape[0]), int(m_joint.shape[1])
                flat_c = int(torch.argmax(m_joint).item())
                cy_c, cx_c = divmod(flat_c, ow_c)
                c_score = float(m_joint[cy_c, cx_c].item())
                if c_score < (threshold - 0.18):
                    continue
                px = cx_c * coarse_stride * scale_mul
                py = cy_c * coarse_stride * scale_mul
                cand_peaks.append((c_score, float(sc), px, py, tw, th))

                tmp_map = m_joint.clone()
                nms_r = max(4, min(tw, th) // (2 * scale_mul * coarse_stride))
                tmp_map[max(0, cy_c - nms_r) : min(oh_c, cy_c + nms_r + 1), max(0, cx_c - nms_r) : min(ow_c, cx_c + nms_r + 1)] = -1.0
                flat_c2 = int(torch.argmax(tmp_map).item())
                cy2, cx2 = divmod(flat_c2, ow_c)
                c_score2 = float(tmp_map[cy2, cx2].item())
                if c_score2 >= (threshold - 0.16):
                    cand_peaks.append((c_score2, float(sc), cx2 * coarse_stride * scale_mul, cy2 * coarse_stride * scale_mul, tw, th))

            cand_peaks.sort(key=lambda item: item[0], reverse=True)
            for _, sc, px, py, tw, th in cand_peaks[:5]:
                tf_full, trgb_full, _, _, tw, th = tpl_pyramid[sc]
                pad = 16
                wx0 = max(0, px - pad)
                wy0 = max(0, py - pad)
                wx1 = min(rw, px + tw + pad)
                wy1 = min(rh, py + th + pad)
                loc_f = sub_feats[:, :, wy0:wy1, wx0:wx1]
                loc_rgb = sub_rgb[:, :, wy0:wy1, wx0:wx1]
                map_feat = _zncc_correlation_map(loc_f, tf_full, stride=1)
                map_rgb = _zncc_correlation_map(loc_rgb, trgb_full, stride=1, use_channels=(0, 1, 2))
                if map_feat is None and map_rgb is None:
                    continue
                if map_feat is not None and map_rgb is not None and map_rgb.shape == map_feat.shape:
                    combined_map = torch.maximum(0.55 * map_rgb + 0.45 * map_feat, 0.80 * map_rgb + 0.20 * map_feat)
                else:
                    combined_map = map_rgb if map_rgb is not None else map_feat

                cmap_np = combined_map.detach().cpu().numpy()
                oh, ow = cmap_np.shape
                if oh == 0 or ow == 0:
                    continue
                flat = int(np.argmax(cmap_np))
                iy, ix = divmod(flat, ow)
                fine_score = float(cmap_np[iy, ix])
                if fine_score <= best_score:
                    continue

                if 1 <= iy < oh - 1 and 1 <= ix < ow - 1:
                    sx_f, sy_f = _subpixel_refine_peak(cmap_np[iy - 1 : iy + 2, ix - 1 : ix + 2], ix, iy)
                else:
                    sx_f, sy_f = float(ix), float(iy)

                fx = float(rx0 + wx0) + sx_f + tw * 0.5
                fy = float(ry0 + wy0) + sy_f + th * 0.5
                bx = int(round(float(rx0 + wx0) + sx_f))
                by = int(round(float(ry0 + wy0) + sy_f))

                inl_count = 0
                if verify_keypoints and fine_score >= (threshold - 0.04):
                    patch = frame_rgb[max(0, by) : min(fh, by + th), max(0, bx) : min(fw, bx + tw)]
                    inl_count, inl_ratio = _ransac_keypoint_verify(patch, template_rgb)
                    if inl_count > 0 and fine_score < threshold and inl_ratio >= 0.28:
                        fine_score = min(0.95, fine_score + 0.05)

                best_score = fine_score
                best_res = CVMatchResult(
                    x=fx,
                    y=fy,
                    score=min(0.995, fine_score),
                    scale=float(sc),
                    bbox=(bx, by, tw, th),
                    method=f"gpu_6ch_{dev.type}_{'global' if is_global else 'roi'}",
                    inliers=inl_count,
                )

            if best_res is not None and best_res.score >= threshold:
                return best_res
            return None

        if roi is not None:
            rx0 = max(0, min(fw - 1, int(roi[0])))
            ry0 = max(0, min(fh - 1, int(roi[1])))
            rx1 = max(rx0 + 8, min(fw, int(roi[2])))
            ry1 = max(ry0 + 8, min(fh, int(roi[3])))
            hit = _search_region(rx0, ry0, rx1, ry1, is_global=False)
            if hit is not None:
                return hit

        if allow_global_fallback or roi is None:
            return _search_region(0, 0, fw, fh, is_global=True)
        return None


# ---------------------------------------------------------------- 3. Modal & Pill Segmentation (Scale/Pos Agnostic)


def detect_warm_pills_anywhere(
    frame_rgb: np.ndarray,
    roi: Optional[Tuple[int, int, int, int]] = None,
    *,
    min_area: int = 160,
    max_area_frac: float = 0.14,
) -> List[PillCandidate]:
    """Segment warm gold/amber pill buttons anywhere in `frame_rgb` via connected components."""
    if frame_rgb.ndim != 3 or frame_rgb.shape[0] < 24 or frame_rgb.shape[1] < 24:
        return []
    fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])
    x0, y0, x1, y1 = roi if roi is not None else (0, 0, fw, fh)
    x0, y0 = max(0, int(x0)), max(0, int(y0))
    x1, y1 = min(fw, int(x1)), min(fh, int(y1))
    patch = frame_rgb[y0:y1, x0:x1]
    if patch.size == 0:
        return []

    r = patch[:, :, 0].astype(np.int16)
    g = patch[:, :, 1].astype(np.int16)
    b = patch[:, :, 2].astype(np.int16)
    mask = (r >= 165) & (g >= 105) & (b <= 135) & ((r - b) >= 60) & ((g - b) >= 24)
    if int(mask.sum()) < min_area:
        return []

    # Morphological closing connects text cutouts inside gold buttons
    closed = ndimage.binary_closing(mask, structure=np.ones((5, 7), dtype=bool))
    labeled, n_comp = ndimage.label(closed)
    if n_comp <= 0:
        return []

    slices = ndimage.find_objects(labeled)
    total_px = max(1, fh * fw)
    min_w = max(24, int(round(fw * 0.025)))
    min_h = max(10, int(round(fh * 0.015)))
    out: List[PillCandidate] = []
    for idx, sl in enumerate(slices, start=1):
        if sl is None:
            continue
        sy, sx = sl
        bh = int(sy.stop - sy.start)
        bw = int(sx.stop - sx.start)
        if bw < min_w or bh < min_h:
            continue
        comp_mask = (labeled[sy, sx] == idx) & mask[sy, sx]
        area = int(comp_mask.sum())
        if area < min_area or (area / float(total_px)) > max_area_frac:
            continue
        aspect = bw / float(max(1, bh))
        if aspect < 1.3 or aspect > 11.5:
            continue
        fill = area / float(max(1, bw * bh))
        if fill < 0.25:
            continue
        ys_c, xs_c = np.nonzero(comp_mask)
        cx = float(x0 + sx.start + xs_c.mean())
        cy = float(y0 + sy.start + ys_c.mean())
        bx0 = int(x0 + sx.start)
        by0 = int(y0 + sy.start)
        score = min(0.96, 0.66 + 0.28 * min(1.0, area / max(600.0, total_px * 0.004)))
        out.append(
            PillCandidate(
                cx=cx,
                cy=cy,
                bbox=(bx0, by0, bw, bh),
                kind="gold",
                area=area,
                fill_ratio=fill,
                score=score,
            )
        )
    out.sort(key=lambda c: c.area, reverse=True)
    return out


def segment_foreground_modal_and_buttons(
    frame_rgb: np.ndarray,
) -> Tuple[Optional[Tuple[int, int, int, int]], List[PillCandidate]]:
    """Detect whether screen has a dimmed backdrop surrounding a centered foreground modal box.

    Returns `(modal_bbox, gold_pills_inside_or_bottom_of_modal)`.
    Works identically when Majsoul is zoomed 0.55x..1.50x or stretched into arbitrary ratios.
    """
    if frame_rgb.ndim != 3 or frame_rgb.shape[0] < 80 or frame_rgb.shape[1] < 80:
        return (None, [])
    fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])

    luma = (
        0.299 * frame_rgb[:, :, 0].astype(np.float32)
        + 0.587 * frame_rgb[:, :, 1].astype(np.float32)
        + 0.114 * frame_rgb[:, :, 2].astype(np.float32)
    )
    # Vignette dimness check: outer perimeter is significantly darker/flatter than central region
    outer = np.concatenate([luma[: max(8, fh // 10), :].ravel(), luma[:, : max(8, fw // 12)].ravel()])
    outer_luma = float(np.median(outer))

    # Detect all warm gold pills anywhere in central/lower modal band without fixed X/Y clamps
    search_roi = (int(fw * 0.12), int(fh * 0.25), int(fw * 0.88), int(fh * 0.88))
    pills = detect_warm_pills_anywhere(frame_rgb, roi=search_roi, min_area=max(120, int(fw * fh * 0.00022)))

    # Modal box typically has lower-half pill buttons (`confirm` / left-highlighted `確認` or centered single button)
    center_pills = [
        p
        for p in pills
        if 0.25 * fw <= p.cx <= 0.68 * fw
        and 0.38 * fh <= p.cy <= 0.84 * fh
        and p.bbox[2] <= 0.26 * fw
    ]
    if not center_pills:
        return (None, [])

    # Estimate dimmed modal bounding box via local edge/intensity transition around center
    if outer_luma < 42.0:
        # Look for bright border lines or elevated luminance box
        elevated = (luma > min(85.0, outer_luma + 18.0)) | (np.abs(np.diff(luma, axis=0, prepend=luma[:1, :])) > 12.0)
        elevated = ndimage.binary_closing(elevated, structure=np.ones((7, 7), dtype=bool))
        labeled, n = ndimage.label(elevated)
        best_box: Optional[Tuple[int, int, int, int]] = None
        best_area = 0
        for idx, sl in enumerate(ndimage.find_objects(labeled), start=1):
            if sl is None:
                continue
            sy, sx = sl
            bw = int(sx.stop - sx.start)
            bh = int(sy.stop - sy.start)
            area = bw * bh
            if 0.22 * fw <= bw <= 0.78 * fw and 0.22 * fh <= bh <= 0.82 * fh:
                if abs((sx.start + sx.stop) * 0.5 - fw * 0.5) <= fw * 0.18 and area > best_area:
                    best_area = area
                    best_box = (int(sx.start), int(sy.start), bw, bh)
        if best_box is not None:
            mx, my, mw, mh = best_box
            modal_pills = [
                p
                for p in center_pills
                if (mx - fw * 0.03) <= p.cx <= (mx + mw + fw * 0.03)
                and (my + mh * 0.45) <= p.cy <= (my + mh + fh * 0.05)
            ]
            return (best_box, modal_pills or center_pills)

    return (None, center_pills)


# ---------------------------------------------------------------- 4. RANSAC Visual Affine Calibration


def fit_visual_affine_calibration(
    correspondences: Sequence[Tuple[Tuple[float, float], Tuple[float, float]]],
    *,
    inlier_thresh_px: float = 22.0,
) -> VisualAffineCalibration:
    """Fit anisotropic scale+translation `(sx, sy, tx, ty)` from `(canon_1280, actual_px)` pairs."""
    pts = [(float(c[0]), float(c[1]), float(a[0]), float(a[1])) for c, a in correspondences]
    n = len(pts)
    if n == 0:
        return VisualAffineCalibration(valid=False)
    if n == 1:
        cx, cy, ax, ay = pts[0]
        return VisualAffineCalibration(
            scale_x=1.0,
            scale_y=1.0,
            offset_x=ax - cx,
            offset_y=ay - cy,
            inliers=1,
            residual_px=0.0,
            valid=True,
        )

    arr = np.asarray(pts, dtype=np.float64)  # [N, 4] -> (cx, cy, ax, ay)
    best_inliers = np.zeros(n, dtype=bool)
    best_params = (1.0, 1.0, 0.0, 0.0)
    best_count = 0

    for i in range(n):
        for j in range(i + 1, n):
            dcx = arr[j, 0] - arr[i, 0]
            dcy = arr[j, 1] - arr[i, 1]
            dax = arr[j, 2] - arr[i, 2]
            day = arr[j, 3] - arr[i, 3]
            if abs(dcx) < 40.0 and abs(dcy) < 40.0:
                continue
            sx = (dax / dcx) if abs(dcx) >= 220.0 else 1.0
            sy = (day / dcy) if abs(dcy) >= 140.0 else 1.0
            if not (0.88 <= sx <= 1.14 and 0.88 <= sy <= 1.14):
                continue
            tx = arr[i, 2] - sx * arr[i, 0]
            ty = arr[i, 3] - sy * arr[i, 1]
            if abs(tx) > 95.0 or abs(ty) > 75.0:
                continue
            err = np.hypot(sx * arr[:, 0] + tx - arr[:, 2], sy * arr[:, 1] + ty - arr[:, 3])
            inl = err <= inlier_thresh_px
            cnt = int(inl.sum())
            if cnt > best_count:
                best_count = cnt
                best_inliers = inl
                best_params = (sx, sy, tx, ty)

    if best_count < 2:
        # Pure median translation fallback when baselines are degenerate/co-linear
        dx = max(-60.0, min(60.0, float(np.median(arr[:, 2] - arr[:, 0]))))
        dy = max(-50.0, min(50.0, float(np.median(arr[:, 3] - arr[:, 1]))))
        err = np.hypot(arr[:, 0] + dx - arr[:, 2], arr[:, 1] + dy - arr[:, 3])
        return VisualAffineCalibration(
            scale_x=1.0,
            scale_y=1.0,
            offset_x=dx,
            offset_y=dy,
            inliers=int((err <= inlier_thresh_px).sum()),
            residual_px=float(err.mean()),
            valid=bool(float(err.mean()) <= inlier_thresh_px),
        )

    sub = arr[best_inliers]
    # Closed-form least-squares fit separately for X and Y across inliers.
    # Require >=3 well-spread inliers before fitting anisotropic scale so 2 noisy OCR points never explode offsets.
    if len(sub) >= 3 and float(sub[:, 0].std()) >= 90.0:
        A_x = np.column_stack([sub[:, 0], np.ones(len(sub))])
        sx, tx = np.linalg.lstsq(A_x, sub[:, 2], rcond=None)[0]
    else:
        sx = 1.0 if len(sub) < 3 else best_params[0]
        tx = float(np.median(sub[:, 2] - sx * sub[:, 0]))
    if len(sub) >= 3 and float(sub[:, 1].std()) >= 60.0:
        A_y = np.column_stack([sub[:, 1], np.ones(len(sub))])
        sy, ty = np.linalg.lstsq(A_y, sub[:, 3], rcond=None)[0]
    else:
        sy = 1.0 if len(sub) < 3 else best_params[1]
        ty = float(np.median(sub[:, 3] - sy * sub[:, 1]))

    if not (0.88 <= sx <= 1.14 and 0.88 <= sy <= 1.14 and abs(tx) <= 95.0 and abs(ty) <= 75.0):
        sx, sy = 1.0, 1.0
        tx = max(-60.0, min(60.0, float(np.median(sub[:, 2] - sub[:, 0]))))
        ty = max(-50.0, min(50.0, float(np.median(sub[:, 3] - sub[:, 1]))))
    sx = float(max(0.88, min(1.14, sx)))
    sy = float(max(0.88, min(1.14, sy)))
    err = np.hypot(sx * sub[:, 0] + tx - sub[:, 2], sy * sub[:, 1] + ty - sub[:, 3])
    return VisualAffineCalibration(
        scale_x=sx,
        scale_y=sy,
        offset_x=float(tx),
        offset_y=float(ty),
        inliers=int(best_inliers.sum()),
        residual_px=float(err.mean()),
        valid=bool(float(err.mean()) <= inlier_thresh_px),
    )


# ---------------------------------------------------------------- 5. In-Game Board Visual Locator (Zero Coordinate Trust)


class InGameBoardVisionLocator:
    """Visually segments hero hand tiles and action buttons directly inside live client frames."""

    _ACTION_OCR_PATTERNS: Dict[str, Tuple[str, ...]] = {
        "pass": ("跳过", "跳過", "过", "過", "pass", "skip"),
        "none": ("跳过", "跳過", "过", "過", "pass", "skip"),
        "hora": ("和", "荣", "榮", "胡", "自摸", "ron", "tsumo", "win"),
        "ron": ("荣", "榮", "和", "胡", "ron"),
        "zimo": ("自摸", "和", "tsumo"),
        "reach": ("立直", "riichi"),
        "riichi": ("立直", "riichi"),
        "chi": ("吃", "chi"),
        "chi_low": ("吃", "chi"),
        "chi_mid": ("吃", "chi"),
        "chi_high": ("吃", "chi"),
        "pon": ("碰", "pon"),
        "kan": ("杠", "槓", "kan"),
        "daiminkan": ("杠", "槓", "kan"),
        "ankan": ("杠", "槓", "暗杠", "kan"),
        "kakan": ("杠", "槓", "加杠", "kan"),
        "ryukyoku": ("流局", "九种", "九種"),
        "nukidora": ("拔北",),
        "afk_yes": ("确认", "確認", "确定", "確定", "是", "yes", "ok", "confirm"),
        "reconnect_yes": ("确认", "確認", "确定", "確定", "重连", "重連", "是", "yes", "ok"),
        "dialog_confirm": ("确认", "確認", "确定", "確定", "知道了", "好的", "是", "yes", "ok"),
    }

    def __init__(self, ocr_fn: Optional[Callable[[np.ndarray], List[Dict[str, Any]]]] = None) -> None:
        self._ocr_fn = ocr_fn
        self._lock = threading.Lock()
        self._last_btn_cache: Optional[Tuple[str, float, Dict[str, PillCandidate]]] = None
        self._last_hand_cache: Optional[Tuple[str, float, HandVisualGeometry]] = None

    _ACTION_FAMILIES: Dict[str, str] = {
        "pass": "pass", "none": "pass",
        "chi": "chi", "chi_low": "chi", "chi_mid": "chi", "chi_high": "chi",
        "pon": "pon",
        "kan": "kan", "daiminkan": "kan", "ankan": "kan", "kakan": "kan",
        "reach": "reach", "riichi": "reach",
        "hora": "hora", "ron": "hora", "zimo": "hora", "tsumo": "hora",
        "ryukyoku": "ryukyoku", "nukidora": "nukidora",
    }

    @classmethod
    def _action_family(cls, act: str) -> str:
        # Dialog keys are not in-game bar buttons -> their own (non-conflicting) family "dialog"
        return cls._ACTION_FAMILIES.get(str(act or "").lower(), "dialog")

    def _conflicting_keywords(self, act: str, wanted_kws: Sequence[str]) -> set:
        fam = self._action_family(act)
        if fam == "dialog":
            return set()
        return {
            kw
            for k, kws in self._ACTION_OCR_PATTERNS.items()
            if self._action_family(k) not in (fam, "dialog")
            for kw in kws
            if kw not in wanted_kws
        }

    @staticmethod
    def _frame_digest(rgb: np.ndarray) -> str:
        sample = rgb[::8, ::8, :3].tobytes()
        return hashlib.blake2b(sample, digest_size=12).hexdigest()

    def locate_hand_tiles(
        self,
        frame_rgb: np.ndarray,
        base_count: int = 13,
        *,
        has_tsumo: bool = False,
        riichi=False,
        meld=False,
        profile: Optional[Any] = None,
    ) -> Optional[HandVisualGeometry]:
        """Visually detect the bottom hand-tile row, tile pitch, individual slots, and tsumo gap.

        Routes through isolated `SkinVisualProfile` strategies so custom tablecloths / tile skins
        never regress classic default recognition.
        """
        if frame_rgb.ndim != 3 or frame_rgb.shape[0] < 120 or frame_rgb.shape[1] < 200:
            return None
        fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])

        if profile is None:
            from backend.skin_profiles import resolve_skin_profile
            profile = resolve_skin_profile(frame_rgb)
        prof_id = str(getattr(profile, "profile_id", "classic_default"))

        cache_key = f"{self._frame_digest(frame_rgb)}:{base_count}:{int(has_tsumo)}:{int(riichi)}:{int(meld)}:{prof_id}"
        now = time.monotonic()
        with self._lock:
            if self._last_hand_cache is not None and self._last_hand_cache[0] == cache_key and (now - self._last_hand_cache[1]) < 0.25:
                return self._last_hand_cache[2]

        # Inspect bottom 34% band where hero hand tiles live at any zoom/stretch
        y_scan0 = int(round(fh * 0.66))
        band = frame_rgb[y_scan0:fh, :, :3].astype(np.float32)
        if band.shape[0] < 16:
            return None

        r, g, b = band[:, :, 0], band[:, :, 1], band[:, :, 2]
        luma = 0.299 * r + 0.587 * g + 0.114 * b
        chroma = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)

        # Tile faces thresholded per isolated SkinVisualProfile
        if prof_id == "dark_tile_face":
            dark_body = (luma >= 10.0) & (luma <= 92.0) & (chroma <= 58.0)
            gold_white_stroke = (luma >= 150.0) & (r >= b - 8.0)
            ivory = dark_body | gold_white_stroke
        else:
            ivory = (luma >= float(getattr(profile, "ivory_luma_min", 148.0))) & (chroma <= float(getattr(profile, "ivory_chroma_max", 72.0)))
            if riichi:
                # Dimmed tiles support geometry only. A click still requires a bright face.
                ivory |= (luma >= 78) & (chroma <= 24)
            elif meld:
                # Kuikae-blocked post-call tiles are neutral grey (luma ~100-135, chroma <=18);
                # avoid merging dark blue-grey tabletop art (luma 78-95) into observed_span during meld_confidence!
                ivory |= (luma >= 96) & (chroma <= 18)
        vx_edge = np.abs(np.diff(luma, axis=1, prepend=luma[:, :1]))
        if prof_id == "dark_tile_face":
            edge_score = (vx_edge >= 18.0) & (luma >= 10.0) & (chroma <= 68.0)
        else:
            edge_score = (vx_edge >= 16.0) & (luma >= 110.0)

        row_ivory = ivory.mean(axis=1)
        row_edges = edge_score.mean(axis=1)
        # Restrict vertical energy to central 80% columns so side chat/avatars don't skew row detection
        x_mid0, x_mid1 = int(fw * 0.08), int(fw * 0.92)
        if prof_id == "dark_tile_face":
            row_energy = 1.0 * ivory[:, x_mid0:x_mid1].mean(axis=1) + 2.0 * edge_score[:, x_mid0:x_mid1].mean(axis=1)
        else:
            row_energy = 1.6 * ivory[:, x_mid0:x_mid1].mean(axis=1) + 0.9 * edge_score[:, x_mid0:x_mid1].mean(axis=1)

        # Smooth vertically
        ker_h = max(5, int(round(fh * 0.015)))
        row_sm = ndimage.uniform_filter1d(row_energy.astype(np.float32), size=ker_h)
        peak_row_val = float(row_sm.max())
        if peak_row_val < 0.08:
            return None

        min_tile_h = max(10, int(fh * 0.025))
        max_tile_h = int(fh * 0.24)
        viable: List[np.ndarray] = []
        used_frac = 0.42
        frac_schedule = (0.42, 0.52, 0.60, 0.68, 0.75) if bool(getattr(profile, "use_adaptive_valley_split", False)) else (0.42,)
        for frac in frac_schedule:
            active_rows = np.nonzero(row_sm >= peak_row_val * frac)[0]
            if active_rows.size < 6:
                continue
            spans = np.split(active_rows, np.flatnonzero(np.diff(active_rows) > 1) + 1)
            v = [s for s in spans if min_tile_h <= len(s) <= max_tile_h]
            if v:
                viable = v
                used_frac = frac
                break
        if not viable or (bool(getattr(profile, "use_adaptive_valley_split", False)) and len(viable[-1]) > int(round(fh * 0.17))):
            if not bool(getattr(profile, "use_adaptive_valley_split", False)):
                return None
            # Bright/pale-gray tablecloth merged with the hand row across the whole bottom 34%
            # (especially during dimmed riichi): use vertical edge energy (tiles have crisp borders/glyphs,
            # flat tablecloth does not!) to isolate the exact bottom hand band first.
            bh = int(band.shape[0])
            edge_any = (vx_edge >= 14.0).astype(np.float32)[:, x_mid0:x_mid1].mean(axis=1)
            edge_sm = ndimage.uniform_filter1d(edge_any, size=ker_h)
            bot_edge_start = max(0, bh - int(round(fh * 0.20)))
            edge_pk = float(edge_sm[bot_edge_start:bh].max()) if bh > bot_edge_start else 0.0
            if edge_pk >= 0.04:
                e_rows = np.nonzero(edge_sm >= edge_pk * 0.45)[0]
                if e_rows.size >= min_tile_h:
                    e_spans = np.split(e_rows, np.flatnonzero(np.diff(e_rows) > 1) + 1)
                    e_viable = [s for s in e_spans if min_tile_h <= len(s) <= int(round(fh * 0.16)) and int(s[-1]) >= bh - int(round(fh * 0.08))]
                    if e_viable:
                        viable = [e_viable[-1]]
                        used_frac = 0.58
            if not viable:
                bot_start = max(0, bh - int(round(fh * 0.22)))
                if bh - bot_start < min_tile_h:
                    return None
                local_peak = bot_start + int(np.argmax(row_sm[bot_start:bh]))
                search_lo = max(0, local_peak - int(round(fh * 0.16)))
                valley = search_lo + int(np.argmin(row_sm[search_lo : max(search_lo + 1, local_peak)]))
                if (bh - valley) > max_tile_h:
                    valley = max(0, bh - int(round(fh * 0.165)))
                if (bh - valley) < min_tile_h:
                    return None
                viable = [np.arange(valley, bh, dtype=np.int64)]
                used_frac = 0.58

        bottom = viable[-1]
        band_rel0, band_rel1 = int(bottom[0]), int(bottom[-1]) + 1
        argmax_y = int(bottom[np.argmax(row_sm[bottom])])
        peak_row_val = float(row_sm[argmax_y])
        # Expand up/down from argmax_y while above used_frac peak (clamped to bottom span bounds so bright
        # tablecloth art above a valley never re-merges into the hand band!)
        exp_thresh = peak_row_val * max(0.40, used_frac - 0.04)
        ry0 = argmax_y
        while ry0 > band_rel0 and row_sm[ry0 - 1] >= exp_thresh:
            ry0 -= 1
        ry1 = argmax_y + 1
        while ry1 < band_rel1 and row_sm[ry1] >= exp_thresh:
            ry1 += 1
        tile_h = ry1 - ry0
        if tile_h < min_tile_h or tile_h > max_tile_h:
            if (band_rel1 - band_rel0) < min_tile_h:
                return None
            ry0, ry1 = band_rel0, band_rel1
            tile_h = ry1 - ry0

        hand_y0 = y_scan0 + ry0
        hand_y1 = y_scan0 + ry1
        hand_cy = (hand_y0 + hand_y1) * 0.5

        # Horizontal projection of ivory pixels across detected tile height
        strip_ivory = ivory[ry0:ry1, :].mean(axis=0)
        # A raised tile loses up to a third of its visible height in the row.
        # Project a second band only where the face extends above the baseline.
        lift=min(ry0,round(tile_h*.34))
        if lift:
            upper=ivory[ry0-lift:ry0].mean(0)
            raised=ndimage.uniform_filter1d(upper,size=max(3,round(tile_h*.38)))>.32
            alt=ivory[ry0-lift:ry1-lift].mean(0)
            strip_ivory=np.where(raised,np.maximum(strip_ivory,alt),strip_ivory)
        strip_edges = vx_edge[ry0:ry1, :].mean(axis=0)
        col_sm = ndimage.uniform_filter1d(strip_ivory.astype(np.float32), size=max(3, int(round(tile_h * 0.18))))
        # Dense-ink tiles (e.g. 8p/1s catpaw/peacock at 1080p) can dip to ~0.31 ivory while white P melds hit 0.96;
        # keep col_active below 0.30 so a dense tile never splits a short melded hand in half!
        col_thresh = max(0.26, float(col_sm.max()) * 0.28) if bool(getattr(profile, "use_seam_comb_filter", False)) else max(0.28, float(col_sm.max()) * 0.30)
        col_active = col_sm >= col_thresh

        # Find contiguous tile-strip clusters horizontally (base hand cluster + optional right tsumo tile!)
        lbl_x, n_clusters = ndimage.label(col_active)
        if n_clusters == 0:
            return None

        clusters: List[Tuple[int, int, int]] = []
        min_seg_w = max(8, int(round(tile_h * 0.35)))
        for ci in range(1, n_clusters + 1):
            xs = np.nonzero(lbl_x == ci)[0]
            if xs.size == 0:
                continue
            sx0, sx1 = int(xs.min()), int(xs.max()) + 1
            if (sx1 - sx0) >= min_seg_w:
                clusters.append((sx0, sx1, sx1 - sx0))
        if not clusters:
            return None

        # Merge small gaps inside base hand tiles (gaps <= 0.34 * est_tile_w), keeping wider tsumo/meld gaps separated
        est_tile_w = max(12.0, tile_h * 0.71)
        eff_n = max(1, int(base_count))
        merged: List[List[int]] = [[clusters[0][0], clusters[0][1]]]
        for sx0, sx1, _ in clusters[1:]:
            gap=sx0-merged[-1][1]
            # A sideways opponent meld can be bright ABOVE an empty gap.
            # Require face material inside the hand band before bridging it.
            raised_gap=(lift and 0<gap<=.78*est_tile_w and
                        raised[merged[-1][1]:sx0].mean()>.45 and
                        (merged[-1][1]-merged[-1][0]>=est_tile_w or
                         ivory[ry0:ry0+max(1,tile_h//2),merged[-1][1]:sx0].mean()>.12))
            if gap <= max(5.0, est_tile_w * 0.34) or raised_gap:
                merged[-1][1] = sx1
            else:
                merged.append([sx0, sx1])

        # Pick the hand strip by expected tile count, not by raw width.
        # After chi/pon/kan the called melds sit to the RIGHT of the hand and can be wider than
        # the remaining concealed hand (e.g. 3 melds + 4 tiles), so "widest cluster" picked melds
        # and produced huge click offsets. Majsoul's concealed hand is always left-anchored.
        min_x_hand = int(fw * 0.04)
        allow_left_bleed = bool(getattr(profile, "use_seam_comb_filter", False))
        cand_idx = [
            i for i, m in enumerate(merged)
            if (m[1] - m[0]) >= 0.6 * est_tile_w
            and m[0] < 0.50 * fw
            and (m[0] >= min_x_hand or (allow_left_bleed and m[1] >= int(fw * 0.25)))
        ]
        if not cand_idx:
            cand_idx = [i for i, m in enumerate(merged) if m[0] < 0.50 * fw]
        if not cand_idx: return None

        def _count_err(i: int) -> float:
            w_tiles = (merged[i][1] - merged[i][0]) / est_tile_w
            # A cluster wider than the hand (hand+meld merged, or hand+tsumo) is trimmed later, so penalise
            # "too narrow" much more than "too wide".
            return (eff_n - w_tiles) * 1.6 if w_tiles < eff_n else (w_tiles - eff_n) * 0.55

        base_idx = min(cand_idx, key=lambda i: (round(_count_err(i), 1), merged[i][0]))
        bx0, bx1 = merged[base_idx]
        base_w = float(bx1 - bx0)

        # Estimate tile pitch from vertical-edge autocorrelation (count-independent, robust to merged melds)
        base_edge = strip_edges[bx0:bx1]
        pitch = base_w / float(eff_n)
        pitch_from_ac = False
        if len(base_edge) >= 30:
            sig = base_edge - float(base_edge.mean())
            ac = np.correlate(sig, sig, mode="full")[len(sig) - 1 :]
            lo_p = max(10, min(int(round(est_tile_w * 0.70)), int(round(fw * 0.036))))
            hi_p = min(len(ac) - 1, max(int(round(est_tile_w * 1.38)), int(round(fw * 0.062))))
            if hi_p > lo_p + 2:
                best_lag = lo_p + int(np.argmax(ac[lo_p : hi_p + 1]))
                if best_lag > 0:
                    est_count = base_w / float(best_lag)
                    # Accept when the cluster holds the hand (+ optional tsumo / merged meld tiles;
                    # dimmed riichi/meld hands can also merge dark background on both sides).
                    max_ac_extra = 10.5 if (riichi or meld) else 5.5
                    if (eff_n - 1.2) <= est_count <= (eff_n + max_ac_extra):
                        pitch = float(best_lag)
                        pitch_from_ac = True
        if not pitch_from_ac:
            # Width-based pitch; if cluster is clearly wider than the hand, fall back to tile-height estimate
            w_tiles = base_w / est_tile_w
            pitch = base_w / float(eff_n) if w_tiles <= eff_n + 0.8 else est_tile_w * 1.0

        # Periodic vertical seam comb-filter: when bright tablecloth artwork (e.g. anime skins) merges into the
        # LEFT edge of the ivory hand strip (or tsumo/melds merge on the right), lock bx0 onto the exact
        # periodic tile-seam phase instead of blindly trusting the raw ivory blob left edge!
        # Guard: if a full 13-tile concealed hand already has a clean left edge (bx0 >= 0.115*fw) and no
        # overhang beyond the tsumo tile, skip comb-shifting so we never slide bx0 right by 1 tile onto tile[1].
        _clean_13_left = (
            eff_n >= 13
            and bx0 >= int(round(fw * 0.115)) - 2  # allow antialiased edges at small sizes
            and base_w <= (eff_n + (1.75 if has_tsumo else 0.55)) * pitch
        )
        _overhang_13 = eff_n >= 13 and base_w > (eff_n + (1.75 if has_tsumo else 0.55)) * pitch
        # Any hand size (13-tile concealed OR 4/5/7/8/10/11-tile melded): if raw ivory left edge crept
        # left of 11.5% width (tile[0] starts at ~13.6%), left-edge bleed occurred -> strip via comb-filter!
        _left_bleed = bx0 < int(round(fw * 0.115)) and base_w > (eff_n + 0.35) * pitch
        _need_comb = (
            bool(getattr(profile, "use_seam_comb_filter", False))
            or _overhang_13
            or _left_bleed
            or ((riichi or meld) and base_w > (eff_n + 1.8) * pitch)
        )
        if (
            _need_comb
            and not _clean_13_left
            and eff_n >= 3
            and base_w > (eff_n + 0.18) * pitch
            and pitch >= 12.0
        ):
            # Use upper-middle band (0.08..0.62 of tile_h) + raised-aware strip_ivory so hovering/lifting ANY tile
            # (including the rightmost tile or post-call tile) never shifts the comb phase during hover verification!
            mid_y0 = ry0 + int(tile_h * 0.08)
            mid_y1 = max(mid_y0 + 4, ry0 + int(tile_h * 0.62))
            col_luma = luma[mid_y0:mid_y1, :].mean(axis=0)
            col_luma_bg = ndimage.uniform_filter1d(col_luma, size=max(7, int(round(pitch * 0.28))))
            trough = np.maximum(0.0, col_luma_bg - col_luma)
            seam_sig = (
                ndimage.uniform_filter1d(trough, size=3)
                + 0.55 * ndimage.uniform_filter1d(vx_edge[mid_y0:mid_y1, :].mean(axis=0), size=3)
            )
            col_ivory = strip_ivory
            s_lo = max(min_x_hand, bx0 - 4)
            s_hi = min(fw - int(round(eff_n * pitch)) - 1, bx1 - int(round(eff_n * pitch)) + 4)
            if eff_n >= 13 and base_w > (eff_n + 4.0) * pitch:
                # Full-width pale-gray tablecloth saturation (e.g. dimmed riichi on white/gray mat):
                # tile[0] left edge of a 13-tile hand is always in [0.10*fw, 0.17*fw], never shifted onto tile[1].
                s_lo = max(s_lo, int(round(fw * 0.10)))
                s_hi = min(s_hi, int(round(fw * 0.17)))
            if s_hi > s_lo:
                best_s = float(bx0)
                best_sc = -1e9
                for s in range(s_lo, s_hi + 1):
                    seam_pts = [int(round(s + k * pitch)) for k in range(eff_n + 1)]
                    internal_seams = seam_pts[1:-1]
                    seam_hit = float(np.mean([seam_sig[max(0, p - 2) : min(fw, p + 3)].max() for p in internal_seams]))
                    left_border = float(seam_sig[max(0, seam_pts[0] - 2) : min(fw, seam_pts[0] + 3)].max())
                    right_border = float(seam_sig[max(0, seam_pts[-1] - 2) : min(fw, seam_pts[-1] + 3)].max())
                    border_hit = 0.5 * (left_border + right_border) + 0.6 * min(left_border, right_border)
                    centers = [int(round(s + (k + 0.5) * pitch)) for k in range(eff_n)]
                    center_ivory = float(np.mean([col_ivory[max(0, c - 4) : min(fw, c + 5)].mean() for c in centers]))
                    center_seam = float(np.mean([seam_sig[max(0, c - 2) : min(fw, c + 3)].mean() for c in centers]))
                    # Mild left-anchor tie-breaker keeps concealed hand left of right-side melds while stripping
                    # non-tile tablecloth artwork (which lacks periodic tile seams).
                    left_bias = -0.25 * max(0.0, (float(s) - float(bx0)) / max(1.0, pitch))
                    # For a full 13-tile concealed hand (no melds on the right), anything beyond the drawn tile
                    # (extra > 1.75*pitch with tsumo, or > 0.55*pitch without) means `s` shifted left into
                    # tablecloth artwork (e.g. span=15.37 on catpaw_fish_anime). Penalize impossible overhang.
                    overhang_pen = 0.0
                    # Apply overhang penalty when bx1 is plausibly the hand/tsumo right edge
                    # (13-tile hand or left-bleed melded hand without merged right-side melds).
                    if (eff_n >= 13 or _left_bleed) and base_w <= (eff_n + 3.0) * pitch:
                        extra_cand = (float(bx1) - (float(s) + float(eff_n) * pitch)) / max(1.0, pitch)
                        max_extra = 1.75 if has_tsumo else 0.55
                        if extra_cand > max_extra:
                            overhang_pen = -25.0 * (extra_cand - max_extra)
                    sc = (
                        2.0 * seam_hit
                        + 0.8 * border_hit
                        + 22.0 * center_ivory
                        - 1.2 * center_seam
                        + left_bias
                        + overhang_pen
                    )
                    if sc > best_sc:
                        best_sc = sc
                        best_s = float(s)
                if abs(best_s - float(bx0)) >= 2.0:
                    bx0 = int(round(best_s))
                    base_w = float(bx1 - bx0)

        # Left-anchored layout: hand tiles are bx0 + (i + 0.5) * pitch. Trim anything beyond eff_n tiles
        # (drawn tile inside the block, or meld tiles merged by a tight gap).
        hand_end = bx0 + eff_n * pitch
        extra_tiles = (bx1 - hand_end) / max(1.0, pitch)
        tsumo_center: Optional[Tuple[float, float]] = None
        has_tsumo_gap = False
        if extra_tiles > 0.6:
            if has_tsumo and extra_tiles <= 1.9:
                tsumo_center = (bx1 - 0.5 * pitch, hand_cy)
            bx1 = int(round(hand_end))
        elif extra_tiles < -0.6 and not pitch_from_ac:
            pitch = base_w / float(eff_n)
            hand_end = bx0 + eff_n * pitch
        base_w = float(hand_end - bx0)

        # Separated drawn tile: the first cluster right of the hand, within ~1.8 tiles gap.
        # If bright tablecloth art bleeds onto the RIGHT edge of the tsumo tile (tw_cand > 1.55*pitch),
        # anchor to its clean left edge m[0] + 0.5*pitch instead of discarding the cluster!
        if has_tsumo and tsumo_center is None:
            allow_right_bleed = bool(getattr(profile, "tsumo_right_bleed_anchor", False))
            for m in merged[base_idx + 1 :]:
                tw_cand = float(m[1] - m[0])
                gap = float(m[0] - hand_end)
                if -0.35 * pitch <= gap <= 1.85 * pitch and tw_cand >= 0.45 * pitch:
                    if tw_cand <= 1.65 * pitch:
                        tsumo_center = ((m[0] + m[1]) * 0.5, hand_cy)
                        has_tsumo_gap = True
                        break
                    elif allow_right_bleed:
                        tsumo_center = (float(m[0]) + 0.5 * pitch, hand_cy)
                        has_tsumo_gap = True
                        break

        step_x = pitch
        base_centers = [(bx0 + (i + 0.5) * step_x, hand_cy) for i in range(eff_n)]
        if has_tsumo and tsumo_center is None:
            tsumo_center = (hand_end + 0.72 * step_x, hand_cy)

        def face_center(point):
            x,y=point
            if not lift or not 0<=round(x)<fw or not raised[round(x)]: return point
            left,right=max(0,round(x-.39*pitch)),min(fw,round(x+.39*pitch))
            top=max(0,ry0-round(.45*tile_h))
            rows=ivory[top:ry1,left:right].mean(1)
            lit=ndimage.uniform_filter1d(rows,size=max(3,round(.05*tile_h)))>.45
            start=np.flatnonzero(lit)
            if not start.size: return point
            # The table artwork above the lifted tile can itself be bright.
            dy=len(rows)-1-int(start[-1])
            if not dy or rows[max(0,ry0-top-dy):ry0-top].mean()<.34: return point
            if .13*tile_h<dy<.43*tile_h and rows[-max(3,int(.12*tile_h)):].mean()<.27:
                return x,y-dy
            return point
        base_centers=list(map(face_center,base_centers))
        if tsumo_center: tsumo_center=face_center(tsumo_center)

        # Confidence combines vertical edge crispness and expected count agreement
        conf = min(0.96, 0.58 + 0.25 * min(1.0, peak_row_val * 2.0) + (0.12 if has_tsumo_gap else 0.05))
        if not pitch_from_ac:
            conf -= 0.04
        # A single tile is ~3.5..7% of the client width at any zoom; reject absurd pitches
        # (span-based check would wrongly reject short hands after several calls).
        if step_x < 10.0 or step_x < fw * 0.022 or step_x > fw * 0.11:
            return None

        geom = HandVisualGeometry(
            band_y0=hand_y0,
            band_y1=hand_y1,
            hand_cy=hand_cy,
            tile_pitch=step_x,
            tile_width=est_tile_w,
            base_centers=base_centers,
            tsumo_center=tsumo_center,
            has_tsumo_gap=has_tsumo_gap,
            confidence=conf,
            method="edge_ivory_autocorr",
            observed_span=eff_n+extra_tiles,measured_pitch=pitch_from_ac,
        )
        with self._lock:
            self._last_hand_cache = (cache_key, now, geom)
        return geom

    def locate_action_buttons(
        self,
        frame_rgb: np.ndarray,
        wanted_action: str,
        *,
        operation_list: Optional[Sequence[Dict[str, Any]]] = None,
        fallback_slot_from_right: Optional[int] = None,
    ) -> Optional[CVMatchResult]:
        """Visually detect glowing action pills (`吃/碰/槓/立直/榮/自摸/跳過/確認`) directly in pixels."""
        if frame_rgb.ndim != 3 or frame_rgb.shape[0] < 120 or frame_rgb.shape[1] < 180:
            return None
        fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])
        act = str(wanted_action or "").strip().lower()

        # Dialog / AFK confirmation modals have dedicated foreground segmentation
        if act in ("afk_yes", "reconnect_yes", "dialog_confirm"):
            _, modal_pills = segment_foreground_modal_and_buttons(frame_rgb)
            if modal_pills:
                # For 2-button modals, rightmost gold pill (`afk_yes` ~772) or leftmost gold highlight (`確認` ~525)
                modal_pills_sorted = sorted(modal_pills, key=lambda p: p.cx)
                pick = modal_pills_sorted[0] if act == "dialog_confirm" and len(modal_pills_sorted) > 1 else modal_pills_sorted[-1]
                return CVMatchResult(
                    x=pick.cx,
                    y=pick.cy,
                    score=pick.score,
                    scale=max(0.5, pick.bbox[3] / 48.0),
                    bbox=pick.bbox,
                    method="modal_gold_pill",
                )

        # Action bar band occupies lower 55%..86% of frame, left-to-right across window
        y0, y1 = int(round(fh * 0.50)), int(round(fh * 0.87))
        roi = (int(fw * 0.08), y0, int(fw * 0.96), y1)

        # 1. Segment BOTH gold pills (chi/pon/kan/riichi/hora) and cool cyan/blue-gray pills (`跳過`)
        sub = frame_rgb[roi[1] : roi[3], roi[0] : roi[2], :3]
        r = sub[:, :, 0].astype(np.int16)
        g = sub[:, :, 1].astype(np.int16)
        b = sub[:, :, 2].astype(np.int16)

        gold_mask = (r >= 160) & (g >= 100) & (b <= 135) & ((r - b) >= 55) & ((g - b) >= 22)
        cyan_mask = (b >= 120) & (g >= 105) & (r <= 145) & ((b - r) >= 28)
        crimson_mask = (r >= 155) & (g <= 105) & (b <= 115) & ((r - g) >= 55)
        total_px = max(1, fh * fw)
        min_area = max(100, int(total_px * 0.00020))

        pills: List[PillCandidate] = []
        for kind, msk in (("gold", gold_mask), ("cyan", cyan_mask), ("crimson", crimson_mask)):
            if int(msk.sum()) < min_area:
                continue
            closed = ndimage.binary_closing(msk, structure=np.ones((5, 7), dtype=bool))
            lbl, nc = ndimage.label(closed)
            for ci, sl in enumerate(ndimage.find_objects(lbl), start=1):
                if sl is None:
                    continue
                sy, sx = sl
                bw = int(sx.stop - sx.start)
                bh = int(sy.stop - sy.start)
                if bw < max(26, int(fw * 0.025)) or bh < max(14, int(fh * 0.02)):
                    continue
                if (bw / float(max(1, bh))) < 1.1 or (bw / float(max(1, bh))) > 6.5:
                    continue
                cm = (lbl[sy, sx] == ci) & msk[sy, sx]
                area = int(cm.sum())
                if area < min_area or (area / float(total_px)) > 0.08:
                    continue
                ys_c, xs_c = np.nonzero(cm)
                pills.append(
                    PillCandidate(
                        cx=float(roi[0] + sx.start + xs_c.mean()),
                        cy=float(roi[1] + sy.start + ys_c.mean()),
                        bbox=(roi[0] + int(sx.start), roi[1] + int(sy.start), bw, bh),
                        kind=kind,
                        area=area,
                        fill_ratio=area / float(max(1, bw * bh)),
                        score=min(0.95, 0.70 + 0.25 * min(1.0, area / max(500.0, total_px * 0.002))),
                    )
                )

        if not pills:
            return None

        # Cluster pills that lie near the primary action bar row (same horizontal Y row +- tile_h)
        pills.sort(key=lambda p: p.cy, reverse=True)
        # Try fast WinRT OCR cropped tightly to detected pills union box if ocr_fn provided
        wanted_kws = self._ACTION_OCR_PATTERNS.get(act, ())
        if self._ocr_fn is not None and wanted_kws and pills:
            ux0 = max(0, min(p.bbox[0] for p in pills) - 12)
            uy0 = max(0, min(p.bbox[1] for p in pills) - 12)
            ux1 = min(fw, max(p.bbox[0] + p.bbox[2] for p in pills) + 12)
            uy1 = min(fh, max(p.bbox[1] + p.bbox[3] for p in pills) + 12)
            crop = frame_rgb[uy0:uy1, ux0:ux1]
            try:
                lines = self._ocr_fn(crop)
            except Exception:
                lines = []
            ch, cw_c = int(crop.shape[0]), int(crop.shape[1])
            other_kws = self._conflicting_keywords(act, wanted_kws)
            for ln in lines:
                norm = str(ln.get("norm") or ln.get("text") or "").strip().lower()
                if any(kw in norm for kw in wanted_kws):
                    # A line that also contains another button's label (e.g. "吃 跳過" merged by OCR)
                    # has its centre BETWEEN two buttons -> unusable as a click point.
                    if any(kw in norm for kw in other_kws):
                        continue
                    rel_x = (float(ln["u"]) * cw_c) if "u" in ln else float(ln.get("cx", 0.0))
                    rel_y = (float(ln["v"]) * ch) if "v" in ln else float(ln.get("cy", 0.0))
                    lx = float(ux0) + rel_x
                    ly = float(uy0) + rel_y
                    # Snap OCR text onto a segmented pill ONLY if the text centre lies inside that pill's box.
                    # (Old rule snapped to the nearest pill within one pill-width: when `跳過` wasn't segmented
                    # yet - it animates in last - the text snapped onto the adjacent `吃` pill.)
                    kind_ok = (lambda p: p.kind == "cyan") if act in ("pass", "none") else (lambda p: p.kind != "cyan")
                    inside = [
                        p for p in pills
                        if kind_ok(p)
                        and (p.bbox[0] - 6) <= lx <= (p.bbox[0] + p.bbox[2] + 6)
                        and (p.bbox[1] - 6) <= ly <= (p.bbox[1] + p.bbox[3] + 6)
                    ]
                    if inside:
                        nearest = min(inside, key=lambda p: math.hypot(p.cx - lx, p.cy - ly))
                        return CVMatchResult(
                            x=nearest.cx,
                            y=nearest.cy,
                            score=0.95,
                            scale=max(0.5, nearest.bbox[3] / 52.0),
                            bbox=nearest.bbox,
                            method="action_pill_ocr",
                        )
                    return CVMatchResult(
                        x=lx,
                        y=ly,
                        score=0.91,
                        scale=1.0,
                        bbox=(int(lx - 30), int(ly - 16), 60, 32),
                        method="action_crop_ocr",
                    )

        # Visual-geometry fallback: align action bar pills right-to-left (slot 0 = rightmost '跳過')
        # Keep pills along the dominant row (within 10% frame height of median Y)
        med_y = float(np.median([p.cy for p in pills]))
        row_pills = [p for p in pills if abs(p.cy - med_y) <= max(28.0, fh * 0.09)]
        if not row_pills:
            row_pills = pills
        row_pills.sort(key=lambda p: p.cx, reverse=True)  # slot 0 rightmost!

        if act in ("pass", "none"):
            # `跳過` is the RIGHTMOST cool-coloured pill. Never fall back to a gold pill for pass:
            # clicking the rightmost gold pill (= 吃/碰) when skip isn't visible yet executed calls the
            # strategy had rejected. Returning None lets the caller wait/retry or use the mapped slot.
            cyan_pills = [p for p in row_pills if p.kind == "cyan"]
            if not cyan_pills:
                return None
            pick = cyan_pills[0]
            gold_right = [p for p in row_pills if p.kind != "cyan" and p.cx > pick.cx]
            if gold_right:
                # a gold pill to the right of the chosen cyan means the cyan blob is not the skip button
                return None
            return CVMatchResult(
                x=pick.cx,
                y=pick.cy,
                score=pick.score,
                scale=max(0.5, pick.bbox[3] / 52.0),
                bbox=pick.bbox,
                method="pill_rtl_cyan_pass",
            )

        # Slot fallback is only trustworthy when the full button bar is visible: `跳過` (cyan) at slot 0
        # and exactly one pill per operation. A partially animated bar shifts every index by one,
        # which turned `pon`->`chi` / `pass`->`chi` misclicks.
        expected_n = None
        if operation_list:
            expected_n = len({int(op.get("type", -1)) for op in operation_list if isinstance(op, dict)}) + 1
        bar_complete = bool(row_pills) and row_pills[0].kind == "cyan" and (
            expected_n is None or len(row_pills) == expected_n
        )
        if (
            bar_complete
            and fallback_slot_from_right is not None
            and 0 < fallback_slot_from_right < len(row_pills)
            and row_pills[fallback_slot_from_right].kind != "cyan"
        ):
            pick = row_pills[fallback_slot_from_right]
            return CVMatchResult(
                x=pick.cx,
                y=pick.cy,
                score=min(0.88, pick.score),
                scale=max(0.5, pick.bbox[3] / 52.0),
                bbox=pick.bbox,
                method="pill_rtl_slot",
            )
        return None


# ROI-only action verification. Physical RGB pixels, half-open boxes.
from functools import lru_cache

def _read_labels():
    import json,unicodedata
    from pathlib import Path
    data=json.loads(Path(__file__).with_name("button_labels.json").read_text(encoding="utf-8-sig"))
    owners,entries={},[]
    for lang in ("zh","zh-Hant","ja","en"):
        spec=data[lang]
        for key in ("pass","chi","pon","kan","riichi","hora","ryukyoku","north"):
            for text in spec[key]:
                text=unicodedata.normalize("NFKC",text).strip()
                if not text or owners.setdefault(text.casefold(),key)!=key:
                    raise ValueError("Ambiguous label: "+text)
                for word in dict.fromkeys((text,text.upper(),text.lower()) if lang=="en" else (text,)):
                    entries.append((lang,key,word,spec["fonts"]))
    for lang,items in (("zh",("确认","确定")),("zh-Hant",("確認","確定")),("en",("Confirm","OK","Yes"))):
        for word in items:
            entries.append((lang,"dialog_text",word,data[lang]["fonts"]))
    return entries

_BUTTON_WORDS=_read_labels()
_LABELS={entry[1] for entry in _BUTTON_WORDS}-{"dialog_text"}
# Keep OCR aliases and the rendered glyph matcher on one label inventory.
def _extend_ocr_keywords():
    patterns=InGameBoardVisionLocator._ACTION_OCR_PATTERNS
    for action in (*patterns,"tsumo","north"):
        key=_intent(action)
        names=[word.lower().replace(" ","") for _,kind,word,_ in _BUTTON_WORDS if kind==key]
        if action in ("ron","zimo","tsumo"):
            names=[word for word in names if word in (("ron","荣","榮","荣和","榮和","ロン")
                  if action=="ron" else ("selfdraw","self-draw","tsumo","自摸","ツモ"))]
        patterns[action]=tuple(dict.fromkeys((*patterns.get(action,()),*names)))

def _intent(key):
    key = str(key).lower().strip().split(':')[0]
    if key.startswith('chi_'):
        return 'chi'
    return {'discard':'dahai','kyushu_kyuhai':'ryukyoku','minkan':'kan','shouminkan':'kan','cancel':'pass','skip':'pass','none':'pass','reach':'riichi',
            'ankan':'kan','kakan':'kan','daiminkan':'kan','ron':'hora',
            'tsumo':'hora','zimo':'hora','nukidora':'north','kita':'north'}.get(key,key)

_extend_ocr_keywords()

def _edge_hash(mask):
    ys,xs = np.nonzero(mask)
    if not len(xs) or np.ptp(xs)<4 or np.ptp(ys)<4:
        raise ValueError("empty glyph")
    small = Image.fromarray(mask[ys.min():ys.max()+1,xs.min():xs.max()+1]).resize((64,32),Image.Resampling.BOX)
    ink = (np.asarray(small)>=112).astype(np.uint8)
    edge = ndimage.maximum_filter(ink,3)-ndimage.minimum_filter(ink,3)
    return np.packbits(np.stack((ink,edge)))

@lru_cache(maxsize=1)
def _glyph_bank():
    from PIL import ImageDraw, ImageFont
    labels, hashes,words = [], [], []
    seen=set()
    coverage=set()
    for lang,key,word,names in _BUTTON_WORDS:
        for name in names:
            for size in (22,28,32,36,40,44,48,54,56,64,72):
                try:
                    font = _font(name,size)
                except OSError:
                    continue
                if any(_missing(font,c) for c in word if not c.isspace()):
                    continue
                coverage.add((lang,key))
                if (name,size,word) in seen:
                    continue
                seen.add((name,size,word))
                l,t,r,b=font.getbbox(word)
                im=Image.new("L",(r-l+8,b-t+8))
                ImageDraw.Draw(im).text((4-l,4-t),word,font=font,fill=255)
                hashes.append(_edge_hash((np.asarray(im)>120).astype(np.uint8)*255))
                labels.append(key)
                words.append(word)
    missing={(lang,key) for lang,key,_,_ in _BUTTON_WORDS}-coverage
    if missing:
        raise RuntimeError("Missing glyph coverage: "+str(sorted(missing)))
    bank=np.stack(hashes)
    return np.array(labels),bank,np.array(words),_BITS[bank].sum(1)

@lru_cache(maxsize=64)
def _font(name,size):
    from PIL import ImageFont
    return ImageFont.truetype(name,size)

@lru_cache(maxsize=4096)
def _missing(font,char):
    glyph=font.getmask(char)
    return not glyph.getbbox() or bytes(glyph)==bytes(font.getmask(chr(0x10ffff)))

_BITS = np.unpackbits(np.arange(256,dtype=np.uint8)[:,None],axis=1).sum(1,dtype=np.uint8)

def _match_hash(mask):
    labels,bank,words,weights = _glyph_bank()
    sig = _edge_hash(mask)
    dist = _BITS[bank ^ sig].sum(1)
    score = 1-dist/(weights+_BITS[sig].sum())
    i = int(score.argmax())
    key = str(labels[i])
    return key,float(score[i]),float(score[i]-score[labels!=key].max(initial=0)),str(words[i])

def _font_action_roi(rgb,intent,threshold,profile="gray"):
    key = _intent(intent)
    def reject(reason,**data):
        return dict(verification_status='rejected',intent=key,reason=reason,**data)
    if key not in _LABELS:
        return reject('unsupported_intent')
    h,w = rgb.shape[:2]
    if profile=="gray" and rgb.ndim==3 and rgb.shape[2]==3 and min(h,w)>240:
        outlined=_outlined_row(rgb,key,threshold)
        if outlined and (key!="hora" or _win_ok(intent,outlined.get("glyph",""))):
            return outlined
    x0,y0 = int(.04*w),int(.47*h)
    roi = rgb[y0:int(.91*h),x0:]
    if min(roi.shape[:2])<32 or roi.dtype!=np.uint8 or roi.shape[2:]!=(3,):
        return reject('invalid_roi')
    # Estimate low-saturation and coloured components at bounded resolution.
    stride = max(1,round(w/1400))
    work = roi[::stride,::stride]
    hsv0 = np.asarray(Image.fromarray(work).convert("HSV"))
    hue0,s0,val = hsv0.transpose(2,0,1)
    region = (val>=68)&(((val<247)&(s0<=55))|(s0>=65))
    boxes = []
    for layer in (region&(s0<=55),region&(s0>=65)):
        mask = ndimage.binary_closing(layer,structure=np.ones((3,3),bool))
        labels,count = ndimage.label(mask)
        if count>12000:
            return reject('clutter')
        for ys,xs in ndimage.find_objects(labels):
            a,b = (xs.stop-xs.start)*stride,(ys.stop-ys.start)*stride
            if .03*w<a<.26*w and .022*h<b<.155*h and 1.1<a/b<7:
                boxes.append((xs.start*stride,ys.start*stride,a,b))
    if profile=="cyan":
        boxes=[box for box in boxes if box[1]+box[3]/2 < .86*h-y0]
        if boxes:
            bottom=max(t+bh/2 for _,t,_,bh in boxes)
            boxes=[q for q in boxes if bottom-q[1]-q[3]/2<=.4*q[3]]
    boxes.sort()
    if not 1<=len(boxes)<=8:
        return reject('ambiguous_row')
    rect = np.asarray(boxes)
    centers = rect[:,1]+rect[:,3]/2
    # Bottom-right is cancel. A second row can share its x coordinate.
    lower=centers.max()-centers <= .35*rect[:,3].min()
    if np.any(~lower) and np.ptp(centers[~lower])>.35*rect[:,3].min():
        return reject('ambiguous_rows')
    for row in (rect[lower],rect[~lower]):
        if np.any(row[:-1,0]+row[:-1,2]>row[1:,0]):
            return reject('overlap')
    if np.any(~lower) and np.max((centers+rect[:,3]/2)[~lower])>=np.min((centers-rect[:,3]/2)[lower]):
        return reject('row_overlap')
    anchor=np.flatnonzero(lower)[-1]
    if (rect[:,0]+rect[:,2]/2).max()>rect[anchor,0]+.7*rect[anchor,2]:
        return reject('rightmost_not_cancel')
    boxes.append(boxes.pop(anchor))
    rect=np.asarray(boxes)
    # All candidates share one vectorized sampling grid.
    x,y,a,b = rect.T[:,:,None,None]
    xx = (x+a*np.linspace(.09,.91,160)[None,None,:]).astype(int)
    yy = (y+b*np.linspace(.14,.86,56)[None,:,None]).astype(int)
    tiles = roi[yy,xx]
    hsv = np.asarray(Image.fromarray(tiles.reshape(-1,160,3)).convert("HSV")).reshape(tiles.shape)
    sat = np.median(hsv[...,1],axis=(1,2))
    hue = np.median(hsv[...,0],axis=(1,2))*180/255
    if profile=="gray":
        if sat[-1]>55 or np.any(sat[:-1]-sat[-1]<40):
            return reject('rightmost_not_gray',saturation=sat.tolist())
    elif profile=="cyan":
        if not (85<=hue[-1]<=110 and sat[-1]>=65):
            return reject("rightmost_not_cyan")
    else:
        return reject("invalid_profile")
    found = []
    for i,(l,t,bw,bh) in enumerate(boxes):
        # Long localized captions may extend beyond the old 9% crop.
        patch = roi[t+int(.14*bh):t+int(.86*bh),l+int(.025*bw):l+int(.975*bw)]
        lum = np.asarray(Image.fromarray(patch).convert("L"))
        low,high = np.percentile(lum,(.5,99.5))
        if high-low<25:
            return reject("flat_glyph")
        mask = (lum>(low+high)/2).astype(np.uint8)*255
        if mask.mean()>127:
            mask = 255-mask
        if not .012<mask.mean()/255<.46:
            return reject('unreadable_glyph')
        try:
            label,score,margin,word = _match_hash(mask)
        except ValueError:
            return reject('empty_glyph')
        if score<threshold or margin<.045:
            return reject('uncertain_glyph',visual_state=label,cv_score=score)
        if (label=='pass') != (i==len(boxes)-1):
            return reject('intent_conflict',visual_state=label)
        if profile=='cyan' and label!='pass' and not (8<=hue[i]<=42 and sat[i]>=90):
            return reject('expected_gold')
        if profile=='gray' and label in ('chi','pon'):
            lo,hi = (35,87) if label=='chi' else (95,135)
            if sat[i]<100 or not lo<=hue[i]<=hi:
                return reject('chroma_conflict',visual_state=label)
        if label==key:
            if key=='hora' and not _win_ok(intent,word):
                return reject('win_type_conflict')
            found.append((l+x0,t+y0,bw,bh,score,word,float(sat[i]),float(hue[i])))
    if len(found)!=1:
        return reject('missing_or_duplicate_intent')
    l,t,bw,bh,score,word,saturation,hue_deg = found[0]
    return dict(verification_status='verified',intent=key,visual_state=key,
                cv_method='roi_hsv_edge_hash',cv_score=score,glyph=word,
                hue_deg=hue_deg*2,saturation=saturation,profile=profile,
                pass_anchor=(boxes[-1][0]+x0+boxes[-1][2]//2,boxes[-1][1]+y0+boxes[-1][3]//2),
                target_bbox=(l,t,l+bw,t+bh),client_xy=(l+bw//2,t+bh//2))




def return_dialog(rgb):
    # Central dark-blue overlay, pale prompt, single lower gold button with dark text.
    h,w=rgb.shape[:2]
    def crop(x,y,r,b):
        return rgb[int(y*h):int(b*h),int(x*w):int(r*w),:3]
    panel=crop(.34,.32,.66,.58)[::3,::3].astype(np.int16)
    if not panel.size:
        return None
    r,g,b=panel.transpose(2,0,1)
    if ((r<65)&(g<85)&(b>r+18)&(b<125)).mean()<.72 or (panel.min(2)>150).mean()<.004:
        return None
    sub=crop(.34,.575,.66,.715).astype(np.int16)
    r,g,b=sub.transpose(2,0,1)
    gold=(r>185)&(g>130)&(r-b>48)&(g-b>18)
    candidates=[]
    for ys,xs in ndimage.find_objects(ndimage.label(gold)[0]):
        bw,bh=xs.stop-xs.start,ys.stop-ys.start
        if .105*w<bw<.215*w and .04*h<bh<.109*h and gold[ys,xs].mean()>.55:
            if (sub[ys,xs].max(2)<145).mean()<.012:
                continue
            l=int(.34*w)+xs.start
            t=int(.575*h)+ys.start
            if abs(l+bw/2-w*.5)<w*.036:
                candidates.append((l,t,l+bw,t+bh))
    if len(candidates)!=1:
        return None
    l,t,r,b=candidates[0]
    return dict(verification_status="verified",intent="afk_yes",visual_state="afk_yes",
                cv_method="central_return_panel",cv_score=.95,target_bbox=(l,t,r,b),
                client_xy=((l+r)//2,(t+b)//2))

def blocked_face_present(rgb,x,y,pitch,height):
    # A disabled tile is solid grey around the ink. Empty gaps cannot count.
    dx,dy=round(.36*pitch),round(.38*height)
    if min(dx,dy)<4 or x<dx or y<dy or x+dx>rgb.shape[1] or y+dy>rgb.shape[0]:
        return False
    patch=rgb[y-dy:y+dy,x-dx:x+dx,:3]
    grey=(patch.min(2)>=88)&(patch.max(2)<=162)&(np.ptp(patch,axis=2)<=22)
    return bool(grey.mean()>=.32 and min(row.mean() for row in np.split(grey,2))>=.15)

def drawn_face_ready(rgb,x,y,pitch,height,*,min_ivory=0.32,min_half=0.15):
    # The locator can extrapolate an empty draw slot while the draw animates.
    dx,dy=round(.36*pitch),round(.38*height)
    if min(dx,dy)<4 or x<dx or y<dy or x+dx>rgb.shape[1] or y+dy>rgb.shape[0]:
        return False
    patch=rgb[y-dy:y+dy,x-dx:x+dx,:3]
    ivory=(patch.min(2)>145)&(np.ptp(patch,axis=2)<60)
    return bool(ivory.mean()>=min_ivory and min(half.mean() for half in np.split(ivory,2))>=min_half)

def stable_hand(before,after,hit):
    if before.shape!=after.shape: return False
    h,w=after.shape[:2]
    l,t,r,b=map(round,hit["target_bbox"])
    if not (0<=l<r<=w and 0<=t<b<=h): return False
    # Ignore small particle effects but reject sliding faces and disappearing slots.
    for x0,x1,limit in ((l,r,.07),(int(.12*w),int(.90*w),.11)):
        delta=np.abs(after[t:b:4,x0:x1:4,:3].astype(np.int16)-before[t:b:4,x0:x1:4,:3])
        if not delta.size or (delta.max(2)>38).mean()>limit: return False
    return True

def hand_alignment(before,after,hit,offset=None):
    # Same column only. Search vertical translation and tolerate hover zoom.
    x,y=hit["client_xy"]
    l,t,r,b=hit["target_bbox"]
    h,w=after.shape[:2]
    dx,dy=int(.36*(r-l)),min(int(.045*h),h-y-2)
    if before.shape!=after.shape or min(dx,dy)<5 or x<dx or x+dx>=w or y<dy:
        return False,"invalid tile bounds"
    def light(a):
        return a.astype(np.float32).mean(2)
    ref_rgb=before[y-dy:y+dy,x-dx:x+dx].astype(np.float32)
    ref=ref_rgb.mean(2)
    use_channel=None
    if ref.std()<9:
        # Check whether a single RGB channel or slightly wider tile crop carries real stroke contrast
        # (pale/pastel tile skins or slightly off-center glyphs can have low central grayscale std).
        if hit.get('tile')!='P':
            chan_stds=ref_rgb.std(axis=(0,1))
            best_ch=int(np.argmax(chan_stds))
            if float(chan_stds[best_ch])>=9.0:
                use_channel=best_ch
                ref=ref_rgb[:,:,best_ch]
            else:
                dx_w=min(int(.44*(r-l)),x,w-1-x)
                dy_w=min(int(.055*h),y,h-1-y)
                if dx_w>dx or dy_w>dy:
                    wide_ref=light(before[y-dy_w:y+dy_w,x-dx_w:x+dx_w])
                    if wide_ref.size and float(wide_ref.std())>=9.0:
                        dx,dy=dx_w,dy_w
                        ref=wide_ref
    if ref.std()<9:
        if ref.mean()<150:
            return False,"reference has no glyph"
        # Track a blank/glare-washed ivory tile face by its two vertical tile seams and uninterrupted bright interior.
        height=b-t
        start=max(0,int(y-1.25*height))
        end=min(h,int(y+.85*height))
        l,r=max(0,round(l)),min(w,round(r))
        centers=[]
        for image in (before,after):
            stripe=light(image[start:end,x-dx:x+dx])
            # Allow subtle dora sheen / hover shading on blank Haku (P) or glare-washed ivory tiles without splitting on 1-3px glare lines
            rows=np.flatnonzero((stripe.min(1)>140)&(stripe.std(1)<16))
            runs=[run for run in np.split(rows,np.flatnonzero(np.diff(rows)>4)+1)
                  if run.size and .62*height<=(run[-1]-run[0]+1)<=1.18*height]
            if len(runs)!=1:
                return False,"ambiguous blank face"
            cy=start+int((runs[0][0]+runs[0][-1])//2)
            patch=light(image[cy-dy:cy+dy,x-dx:x+dx])
            if not patch.size or patch.std()>=16 or abs(patch.mean()-ref.mean())>32:
                return False,"blank face changed"
            row=light(image[cy-dy//2:cy+dy//2,max(0,l-6):min(w,r+6)]).mean(0)
            side=max(3,len(row)//6)
            if max(row[:side].min(),row[-side:].min())>ref.mean()-22:
                return False,"blank without tile seams"
            centers.append(cy)
        shift=centers[1]-centers[0]
        if abs(centers[0]-y)>.15*height or abs(shift)>.43*height:
            return False,"blank outside slot"
        if offset is not None: offset.append(shift)
        label="white dragon" if hit.get('tile')=='P' else "bright face"
        return True,f"{label} dy={shift}"
    start=max(0,y-dy-int(.105*h))
    end=min(h,y+dy+int(.035*h))
    band=(after[start:end,x-dx:x+dx,use_channel].astype(np.float32)
          if use_channel is not None else light(after[start:end,x-dx:x+dx]))
    best=-1.
    shift=0
    for scale in (1.,1.06,.95,1.12):
        hh=round(dy*scale)
        if 2*hh>len(band):
            continue
        pattern=ndimage.zoom(ref,(hh/dy,scale),order=1) if scale!=1 else ref
        if pattern.shape[1]>2*dx:
            off=(pattern.shape[1]-2*dx)//2
            pattern=pattern[:,off:off+2*dx]
        off=(2*dx-pattern.shape[1])//2
        strip=band[:,off:off+pattern.shape[1]]
        rr=pattern[::3,::3].copy()
        rr-=rr.mean()
        windows=np.lib.stride_tricks.sliding_window_view(strip,(2*hh,strip.shape[1]))[:,0,::3,::3]
        means=windows.mean((1,2))
        centered=windows-means[:,None,None]
        scores=(centered*rr).sum((1,2))/np.sqrt(np.maximum(1,(centered**2).sum((1,2))*(rr**2).sum()))
        centers=np.arange(len(scores))+start+hh
        scores[(means<95)|(abs(centers-y)>(.85 if offset is not None else .44)*(b-t))]=-1
        idx=int(scores.argmax())
        if scores[idx]>best:
            best=float(scores[idx])
            shift=int(centers[idx]-y)
    if offset is not None and best>=.80:
        offset.append(shift)
    return best>=.80,f"correlation={best:.3f}, dy={shift}, slot=({x},{y})"

def same_hand_tile(before,after,hit):
    return hand_alignment(before,after,hit)[0]

def _outlined_row(rgb,key,threshold):
    # Only for the slanted claim row. Geometry proposes locations, never authorizes clicks.
    h,w=rgb.shape[:2]
    scale=min(w/1280,h/720)
    cx,cy=w/2,h/2
    def read(k):
        x=round(cx+(224-k*188)*scale)
        y=round(cy+183*scale)
        dx,dy=round(69*scale),round(37*scale)
        if x-dx<0 or y-dy<0 or x+dx>=w or y+dy>=h:
            return None
        tile=rgb[y-dy:y+dy,x-dx:x+dx].astype(np.int16)
        r,g,b=tile.transpose(2,0,1)
        dark=(tile.max(2)<88)
        # Require outlined lettering above the coloured base.
        rim=ndimage.maximum_filter(dark,size=max(3,round(scale*11)))
        center=np.zeros_like(dark)
        center[:round(55*scale),round(9*scale):-round(9*scale)]=True
        if k==0:
            ink=(tile.min(2)>130)&(np.ptp(tile,axis=2)<65)
        else:
            ink=(g>145)&(b>145)&(r>60)&(b-r>22)&(g-r>15)
        mask=ink&rim&center
        components,n=ndimage.label(mask)
        counts=np.bincount(components.ravel())
        mask &= counts[components]>=max(3,round(6*scale**2))
        if not .017<mask.mean()<.31:
            return None
        base=tile[round(44*scale):round(66*scale)]
        br,bg,bb=base.transpose(2,0,1)
        blue=(bb-br>35)&(bg-br>18)&(bb>84)
        neutral=(np.ptp(base,axis=2)<45)&(base.max(2)<152)
        if (k==0 and (neutral.mean()<.32 or blue.mean()>.11)) or (k>0 and blue.mean()<.22):
            return None
        try:
            label,score,margin,word=_match_hash(mask.astype(np.uint8)*255)
        except ValueError:
            return None
        min_margin = 0.025 if (k == 0 and score >= 0.58 and neutral.mean() >= 0.50 and blue.mean() <= 0.08) else 0.045
        if score<threshold or margin<min_margin or (label=='pass')!=(k==0):
            return None
        return dict(verification_status='verified',intent=label,visual_state=label,
                    cv_method='roi_hsv_edge_hash',profile='outlined',glyph=word,
                    cv_score=score,client_xy=(x,y),target_bbox=(x-dx,y-dy,x+dx,y+dy))
    right=read(0)
    if not right:
        return None
    if key=='pass':
        return right
    hits=[hit for hit in (read(1),read(2),read(3)) if hit and hit['intent']==key]
    return hits[0] if len(hits)==1 else None


_ROW_FEATURES={'pass': 'c$_uPX;<0^6b9fQ($2Ilb+@D90wTzsgai^v1VIqlL{M6^ZYVAwsDLCaR$Ik=L0n02X|>yFPdn4;nfXnV&YZdD+;7i)?|Ya#&gF8)+3Yd9N72o6r?v~@IjLkSl_X<J3*k_JN>CI<lGO6d#Nd2vCwF?n9<Y-=I#^nbXoyaXXO2^eWRi?7g~Op~lGRIr`53j}^Gv*sWR7#$t)<z-?oKk~FlZ5sz<8#3GC@UVri0;7$hQ=ac=b4L_AO2gdtUC6ulD0sO$Y9B;27p|VoDTkH7rxqbT@_>M*=~&-D}5eQ)As7-kD*$c5!#nuhj*ULntyF@?>(+E=b+l6;F^3_2`HW9T-M27#UbUy~y<H=Em$G+NW2mVi)x3d`I|vEK27SYN(A^P9~nKA{QGr6`=`s=<LSni@aa$pB{ujnM$T`9?*2QXDHVnqv>5jD#n*6Du9e#((8oOl2#D|=4a>hqS6=gf(p3@6m=gl%(20}ZzdUf**Qvp6BIcKPVK!)b%_QNs^Hn-W}b<G&n8@e4Ddse0L?HPh-+ILXD+;f%a`h|DCv=zGyotGdE-j*Y%)eOQJKMJ0VRqMVr1j#!<k41jWd_29CPUb1L0nwSfvo)pd$r^kMvQ735j%OGc1wBtZ}ALSP7lb8wgn_Fa>(E7w{Vef}!0M1|iB=&)kXWMV=XN)AX2zA%0+nq^~ae+ZPM_y5to*2L#VB+%7O571m*eo=+?+j5-r%45bv{#*ANNTCruWGSbHG{g`_Fr$4svVOTM~eRXPX#bIve42rwl<`pIZ2(?=q7T%yPeY1`>apP-&+|AVieSJF4tv6oW+@#t78MntOYw7Uln})9oL(S@~jlM<!FMWHphYL2c&Yd@TNA&j18Brr%-nv|E<u>#OA%q*g&WK*zUiWiQauHF?N>=Xj0c<MolkDCV#?nW7heUm2i(vB1E36Beh;38)F3j=W-&#1>d{Cx3(4^ia9qVs*h0UAq?^oP&GI<@;4Ky}SU%gfYm6D^_+TE6H{=*wXgE~#Z(gV%x`vU#(-HY<3%};l|jTBxE*v&Av^7;L0`v_LyoHwue(4EhB+Bz^Y3$^TwL_VAh?PPcjL-d!A*0QN+4Q%CAadi1Jd9iwuQ;tMQ$I9n#_sSZH-(IbuKYcksu@qb>hI+E!!cPbDa*nQApMCpzhF4iRI$8UaH+ug2j~_IzQaFj#Zhrr|u3w;llBSZf66N`wfB)-v8QQ>oMW1hzvwd2u=JCTKQQ-EExzb9Jk9acs&R6fsfyE_7O-8s>nf>wC-#e8uRasTTZ`BnX*y;6n^n$7iFufuv;d|u8RdDG;Zfgl@)Y;umxRe{d|GrixG$7ojW^OB|;_;&=!v4tW%eBIvqmNoFt(=;odPPkg?jCfzoP9R5y0{JFlpy*pErH`243W1tm;YMUrs;cTt1aR_$3a5g0$81HSHH8*VYl|`Bu`6g6<Td4uIa!~wF-fi3L*REmj@4uo49&`NDT;}epWjiHfwK>$!O5wL?^-O|1boB03er%1>9!7h)3`tp|IP=Mzh##GIp~)*diJ>S<PZ4ixqO2Oe&Fx#Uhc2?=)G&e3Qd&v-}&a@6xf+|M!3ZK*4IMR4Vz2+uPfP{{Wy?I|=', 'chi': 'c$_7Wds7lo9ELxOHICv~7*pQTB)qV&7zivVBCxx1k!v83P>`Uetn50IscDENitL)ZY9ynj&E$yMq+KSb+w@&JOwXU^`Mqc6eK#iD-iH$uMJ7p-8Xq1ViN!`o!qGIt&^cz>?+O!B0Fs)TN<@a;Ce#!05gFhznTXd<OeQH1B`NC3kP|T(5L573hNkJ|*<c`&Ed5B4RB|$eBeumwhdMH|lw+9H+0alNypv?<BH>c%=U8@J6`f0GHyAn{48)U3DoG>=V*HU#IsS@e$CR=8^a_ZsB?56`lt_#{iG_Vwr<Z2g4WA-1znsp}x%HQ!Ag;t7dJL$!ze_vMa@-sOE8H`S86cUcUW!0+nMNgrrBQZki<|T(>@vsmm+R~6Ob{};TIC~|<;R`fD?0#=+s?V+cq+4!TD3?L2AJ5&=eY;bo&0}xD9AAp5BpLY&5Sy-vs)<Sqb~}D!W(XFVKUSwGI^YK8wr`GolD#M`}<69lq+P1jh$^REp6%nyUk_|3w<*(Bz<srxS$eZF|7y|H@5Uz27t1d?M=by2ITdJqoduy`rEg)Pubj1lgMPV0@sf>29{eM7f(-5)*zwSy>(nH7PPmd7K<6jP`uf?DNcMkKQFqPt;zQv0q-<*4aR=pOnykQt&**tolM{La%U$OfOP#0z6?cCqaoZ~n|gGu2{TB2dtb71pTB+G)A9KA0*%q2*M}T8b+njQRX=}mnv$n4FOM-^O}qc5P_OUR4F%NKaAl1^d9vBfugm|uq^c`Bh_}Y;DqXiW81%xGJYgH(*;-v&ll^tBsjO)#{8+l)h#=~Kf6xiHV_0JaU#aC`XXj4-)mz(tF6<TUsxF`JzQ^UT+wh(~92HiWHjB*I()YiA_ZkFpg~#mz3tP>l&ZzEAxxhxBUH<<4^FUNByXSNa0EL$-8~gM+Sa79Ej6WE3Kvx=MGO%xH4A8i*w@0f*y2Q0rSIf%E%IhGB1gwjKkU<ZWMy*nIDdcd6NYvUPkwD^qhShx;', 'pon': 'c$_8B=~EH`7zXhFrLxQ;bdm-GITsdLKyZOw6juf0NE8@BF$4|pNZ6&kveCc;1=fp9O&zCEE6vFZm2}cSrgeHgzQ1{%5AVW2tJ6C`5O@T~iT<9@eS)w3F_I+H<glyd^<b0=PDG=FzF;sE40byPX32DFHqqs94Td8GRmBOSuhZ}E>Gl{9OC&|6r^eb{zR3L|ffJFiryfBJEtm{dqwh&_ZmiQ2pzb(65a{yyOfnrNt3~94INY8l(=oR@5RQbqTQOKJQ^-`KaT6p}j83YYNvitR9l%4zDk<9R?b3^s<13%^B5N`vvBuM><g~}z+XyuiGYiYhkxF3)x#UDYE{8CwKb1<7JuU~-Fuk0~WM(XUfw(R18D3pmjj5Uv$z=MC-6|Iv$5&UU8aZ4*Vu>%UZDe9?V9WIM$GHx@!6E_Puc!1ZW)m@y`MSB8Fhgu*hu3L|J1y-tpl)fy#}!o%f8E;I97>LfMI5lcp&lEtyId$Qx|7g&W)|mN-nGvfe6}yu!Bk^)x?YFd%r<ZB1>mXu?*s!#%?ZQN{#|#uT34fW+ijqD{_tP|vhDvGVxT)QHvVNJ%Hg3}6t&x7M(@$_@nLx8_~+KU`IBvA^kj_t5=K!(V>Ol6?q#=kv!~gM#Sh;OuFi(mRzSL3gJ{&MR;&cSI&zF$=5kkykTjb6bAIW2TKt^BlUG;U>uAIUQL0=&KbVB`^ZRao%w7hB>RPCjCa7vP&}`$Z;zB`VRe5ol#DBW}=KS>M*~Q@}sDN*?R20!lGz$7dc_R4^G4Eer{=K`qy}i2`DPlCgY5)PP(V#6b<?fDmvwv@|4_7|_*jwo4Jmy#}CZj>$*q|$8&Sn4Pes7G}M9*k!X5oW;rpVl6q^KU#NuQLc4H#IO_o(Ovz4%!fiw^*X|5T$zB=r2e$Axr`u(A>q2?2o5=TTCptD(N3hLti%0!by6Vu}O;K99?xM2k|-fR&0W`MrQbiYVc7*lcP~qk^lI3OUsii$M|apV;gQ7V96%TXuZ'}
_ROW_FEATURES.update({'skip_j': 'c$`gC`BxKH6#hf%0ty5}7DC8m*7xSkOeT|MvP{BcC)<z(!9!fAKrMQ#)z(_6ZCxlFJwl;Jh00M`j<woy`m29a-%PNl-<iC;%zWSd?!A+Dc?cm7c?$>v9`WW4-dr&N28V$cYr`@O!{P;*1XIBygcSf2KdG#xD>A=W7GE^Ym@uhFR@lo5-?g!BLW|5<PNok-n_7+)&=JfHw!)X`0sfaEu<~OWnxbi%1rVobk)cJiynyA^HN;Wz25-48SWXPZbq!K<w`{&^fjQ<g+!JK(L6?k^!{tCJqGij~YNZ^eh)><ZPJ-DDTn9i(EF@Y+M;+wFkXEeKjas!*DrHrXwc2GqhGHNni<U<qf9ITHI-3RYQZ!ep)+da5ty(T>(P&7|%SR&Y6mDMsT$d2XL9xEInpOlJ1|rF9*=V&I4a2Bc%VRMmV&vj8Gm2F^PA^oyz47wRN*O^MUVZ%RryHuAZ%&_Ww_DAIX*8Y=1+tyHJHO7&=mO}rE&0vnQtQ_4-bw=Sikg42|7NYIOioX>$J4o5xlqg|WO3~3!(UdP@4vhRgFG)GkZiAPEy&W+!K+0X@K@Jf>}_32LAl&)WswMQ)(D8H#f{}gBryHv?XoD9>g|a5X!qb6>p%N?|0W8SU~F-1XPNhr923-`e*XfKScob=Zy!92(=>VIkNu8cnW~Q=qPF~08;P&~`A86_&c}T)c;#8CaN*u8<MYq$U*j_y4-(g3ZN|v}sc!wXERF^O0)9t+4tda{_rL3;aj{PNsqnY&?sm@KTojA3?CV<$yM8cE#B{IB(@Tfjx@S}n)toWain@re4-Y0>T%$ty)rI9dFAevw#|<`Cqfb@{<HL8OBr(iFSL6M=x^tM6JD2C@=cj=0t9OTQZx_5?5BKBl<Bb1y#i6BThw-JG4h5dS2oA?I6%A>-|I9gEBtTd*TPA!r|K6<3ZhyER?u+hRX9fpnYWA^mp0f}2pBi1-E7$~01vX{#aM9%i!0(%%n^x`Yo$W8!{z2x!$DQy1w0ooW$?wlZN`*{#q?h_(XS|P4gYJRYZ#$FrK^jt{qnFQ1Jq|rf_WAP39)0iQjUKyL%-I_2PLR)OBd3G+7SSnhMC`XkI#XQFfS08hl9;`qIeI=jVN=@YCWsz?CwV$ut7L5a6{kO=v&Wnv=ENWyj#9^Lr%xO^X&)geua5;6J2^2Z5=3EYvRREed;8${crh>a^`1oOG<W=Xubm2p!y&=Z@4yOz1f<VLfli$vWvFUKt2tp9B`sAf<#V}=3dOjVi1JVhg+huV2P8oh@hRXDuF4Nulj*UjH{NXEzjdWjD(3UKj6Rmul8KlajfAlzD9e&0iGpAaCcu&u15)i)D<968$Fy837IN8)o=znbiMXi=D_9f2608x>(NQ#yI7(&pR3e#7CgL$Ox)nTtLw6%v6M)5YkisA>_%ZOHAibVpk7u|Gx7+P<IUN>;98M>`Foup`$2fyO5gc1W)_mg3X^h7nNfJK7H)2ujnCj@V{{#N{FSAL|IR', 'riichi': 'c$_7a`BM{j7{>pYj&*{75(A2;$=+8syPHim2MI}bLkJ`xA>5)Eb%Y{nD;=faMZu#qs4d5M0dkGtf%O6v?Ubrjq>iZ7_-nr#pPBt(cR$bjKJUBVSqOq)1O-A67=d8~L2(=-NE|29A}N}oD3Ty>ilU81mW5%10XP8n^+GWq@ERvbl2i>Ou+S7v0G<X87=}OxwE>_gBLf%=Q|~|%id1P%v^yo90z6}6jCwr;gBTEknJgB`>988{bSDf4C`l0{=P22>E9~H?bOQ!5Kn7K?$r*{(?r$ow(kP~e!c_xJQI<&8z~D*Q49p-74MS>v2ttL(slM|A{l@}k^6M11Ix|U&RfAWDld{MQW|3zo1O~Xe7S_`-I0V$@VA3;#AuybvSs^euHrAym!9Yc&OJG1&L>&Mj1f}Z=P@kVg(+kE)hULvR?~W_eGgr?K3|*SM{<F)X@~CQ{c>jUUQ>WW%taSPr#&CtvJsrJ66SrpX4EJ=low|Iz-))Cf84P-Y^H(?of1<(0P-=aQH1F=8x-rt%(LOsrcYKG;3J#@E@TvO;+d&B4ZsbGfZ{JKt8C;D+mQKuG*y|IR;+gvorsqfMS;k`X2GXAkMj4UiLcKQ^7M?wwEXKjn0C8e9VGflNM~=4ERo_{fZ(-blfFID{IIta4!`J3s{_|qt!TeMRB}_IYXh)jvb}B=IhejWsu#CN5nHI%>UojvUfkD*1@h3}5&qjakZVpR?R9;)RtzO12t=u>{bMEo;r~STLpFW-?%(Cp`9kR?pdV{H<uc=)5eev;+1XH=azP_&3O-#LOOCD%A_(LNvJxqPvXK?ytZ`^NVP)J`Ol#|5HYb&YG%STaXZCzbWm7SjcyY!bmN3JZ~Z*@HS@?j_B@_OAE*d+{YvUVx4p7zV1QmNEp7>m_ZSH&f`ciehm=FN-w(Kg?oU*1Lv#3Cn-&{j`~;YMD~PVEmpO{G50^*WJgRb@OTZz?{3_cZMb*v+n%<<y%%j*b+xRoizpCD8Dz&$n%G^1qe2<F@=fsXP{oM$1rkxA9_S{BUyQ-s{h)WjQ-bi{>;pH|=dS>VJAMVMx4u(kd2c*J<;&Acf&@(15i%h8JhsA|(|g?>{_|)?{TB<TdY2gqaQ5RLi;jb8p7JPee+0wl>CComsJOLdV<ft$uCx7R1$g$g8Jw*W|$s4MHwfe{B5Tt%=^l9i7d)T1J-My}j<q*|=_P{=loVC%b*SCue6aCEI_yo0PM2A#1kw%<}We?h<69E-ycSE9pJ`_}!;Rp4IV-ql<6<`lB!YUC)VwiQ2xquRkm(8ZEUsGt?c_Wv)jBo5d{9dTln|IC)1|H}voAu4+l2m64ILMx)WJ)hov@SXUudTjn>KwMI`UUJ;8%!ev39X>(>is#)!>hBR5a0*t1>kAo)k>%Y}xuF~iTl*FV!94uU=%Ywzlibv3IfVO64=m<^}Euz^h@I22^@Yc<FS!O0jj8(*9<p3@X28#W%&s*d!bU5rHCt3k(7C4?WnON4y&<v)lEHb!2WtA=g$5r-uirg+Iz$FQk7C_}RtkUYA5&IvjdNs2', 'kan': 'c$`Jlc~2Wh7zg0*VhRnug7MmT+4bH#d-+<Q>jU2h&|;3DqADRhfU4;q4MY`fk`fL(rcEIjn$}5Fp(<8dscM^$wj>4oT{>%!`f8+=cAxp_ot@Drk}Qj|;_-4Q#!CV?FCGq#*NeL-mZce%k!4xwau2{zS`-DK8vukZzZhLkGYl<@q9jWSELkE6sD!QuUGjf8d@wA`hH-kb&Vf8ymU&T^x?**69t|O@KO_+r)Nq!_M{nP`>gQlMoWQammdgY<wwuj#i<Tu(l3*8-BnWKo-qywyh86TRvhvK`di|?O0eTi{8Wtr<aES_}B78kptJUTy7Y;SUOw@LEcK04kcYEMihNegg{y-Qk0>IIPcX_K;8^<w+iv~O?&u%uG2jAZUuz%PZ#Zd$aHEdnr2+~*nY_r~ItX4$K;c)XjK_u_*|M+BuVP$_z<9R<x;xHI66yf%~x3a$7_@;iRzI`){q6kWJI9n~w-z-sDu8;<x%8QCi6ansbixVqfEZzO~L1P+BKHUFO#weGQ7$z|{hGD*ZJ}r<7<HO;YTM`L$YH@jUd92#l-TeT!$D6HY6qWsfAm!vziEu1iNV53+I>RTE0a?O{rN;K{Ecr=ue-$|F<3Am);Yw+=Qb|X$#bQ364P*3;=T&DYnTSgggMg*Yd9<+mXh%cb_Jwx)LwkH|bhKP5m5TYC#vy@?mvxMdClZ=02-F}NB<Zy$KU_n+lJnkg&oV=WO1WGr77O{b;uxB2y>6$GU|iEQxZwhenypu#9xS+rvaayYe?A5@%+314*-T*A7F~P!=GQqJuf=?7RFu3SEnrSOI;`>5Sj4(?^!J9{Qz{k&qZ!~<?)u@Iljom09Fdqb=wvdZ?@Wz3ncCCMb)PwilC9(4izcm9OxxU;k-YZwuanO4GTL{UQHM<C!P(g>6P)$))=Fxv#$2*ofAw$6h35--Pyga~w_2~y&Q98ku3n?bN)4LL=*&!2yfoRqALyAnI{5hOqtoM$jNW`MgCot(*;(i8#lz&=2xT=J5vRq@Prs}5hPPI^-hSuy=_&mD7#&DvGHK8g+54ySVy|j{3lD}E+hvp?u)!&%$5j?A{c5C7X?HrEKQab6GcuBjlRe1$zwEIF8y5@(rD2pKD2u6z8%%w@c)U^(4YRLKp4~7aiBu|)OlXqLz)%Jf+8}E)TQHKaTgsZ#0Y=JjH?oeti8->TUroU+)?%?pm@=D4H5gRAh{<Fb9<ZQ<XRHj*M0exjc7wshsE}&0XfzTIg#vz6RsDV+Wwp3)v&qIsD==3-Jh^Np?)OC#I*ml2g)OLR09vnCCTWSWn5;|*#uoC~Y&JcTN+sj5t__D_Fr<Ni-{*rGULZ2C4>-9C3N7q5uBYl2rb4Sr&-qm&D-z3!;(xn3#|Z', 'tsumo': 'c$_tq`%fHI6vzJuV`C_f6?T{1Wp;MwJ+r$rv(MSN^W0@y+S1nUZlNTg6*Y)S(@;tX0j=_b#+Lp->`M>|1q%sn)24`)mL@=Kiqu*uR1+Uj(Z9fZ7d^k+Iro0<_nvd+o@-f_Y3jO(%&?G|aKg|u-Ox214!UkYUoRN|0O80pkipTkYzuyA8bUP<fYQ#AAxF1t6LN-u<c<FpAP3iU<RS(nBjGqGiIhNy!vKIHNeVzafT}@A+gZ|p8s`#eA(TQIK!ee0D%8>woG7xPw64VkK~#6nGGGSj7@zJLd?U&$Is~;+o={0)KzDzOEGROYZ4?Cs1+7Gc5YKXI_od61x}zagE7iq90Rb*C@cHPKcWItEa&EXI!lr<xurX7!k9G}>jZcgX@1@O5Hj^=pQuSoAbA0mJWJfTlpSmz|xr67@AVzjvxNvEFYI=I|Y^%wLkhUxx7EDPfta9S~?CemSlB7_}$kowyI-({?&_6ysGjsL*qD*j6SbEzs0Z{k=fn#R)<lNkej79{o!qoMd(FQ!B#z?CEy)Vx1A^k*HVghtjGoieQ=X;uT5bV2i``U*b$p!mv-nw})hwBadfS3E|)|bs*Uw{_WV_JY#HC5&5v-5YR-sFcD7QQ)y@px`_;j8IfU2OmU{dQfTbAEBGv9)h#WbWQ<CoaN2oba_T++Xa*i{pz+S7^*Xxb$Fg0O1Xm?Db@BEI+(^Z~o58%IfNHPyh!GH3W^Bm8G{`?&#^u-Ts=!h1HcgtIh^8=OOlfFt_~eqldT8pX}@H?#*~)Wlu)uUHc~H+r4qpOS&sV6W=|)-{zLYS|XhP?7`ZT_4S#SH0O1@Yuz<WDxONI>9CtgQ-Onr49V#m{Qk$spZF=w-8eP>=;^by<sY8)J3K)_k|fg0##w7mW4@3RSs`1<AD}%wPhYHGjJkDD^VaI-*7~`_UC%bV9Fm$&D-!PU(nM49vF4_ug+d{JBp2}XJpX;`W6B}tEX;Lq=z6cKqW`DOj&dxLObEEU)`Jnv%}q_kVliKM&8o!)Uu<uj5h}vjT)jqDJL_ty%3t63?Oq#JS?#QJmX}pyY_XWL4i%2%55``NjQ;xPlL5Svx9c;uZKlEuD|=l78-HxwIBn8x<9%`&PDV@;%jOU3SXJ)sKhMwF74BFz3uy!0b~PQXsX9FJbbEVi?U%o|ueoYy4^1-G-bjV-)Wfy00}cmgX5p=Z?FL|qN-`mO%c`@V-rxLd`{%EZm$`63Ot4t>Zt8fC9;&WnHG79f1xY31v1nA}d}X`+p!J<>-L6X9>*qqO^CgGZQC{U2RNJy(GXPadC6kF*EGA2$7zwkuvuxMPuQ)se=?jK^LdsR{q$Q&y4ZB@IaX@Jq(veVz=Q)mLh#*N*6p7h7&SeZ>KxNctAe~AkAdHkF;c!SO(JVvL6ityN8LZEy0DOaXUJjHY5{{PW|6!J4D3YQOPLN7mhUd!gdWaEtcqlAD3K<H5W|)#PO%Wu-34$d51$J}AsQ', 'ron': 'c$_Vi3vU!v6vw}ZF}1Yo&hB<+cjx_{-PxV@?96uCLbopsXpD#m#%M7{8%Y!m1`?EL8o){gD?+s?G=YMkRZ>uB8!eP=OS`NsG<*rqo#kX6_s;#D|2gMA#`k@{h|KefezDPZ!5rIhJ$Si|+w)w<fl=2*By@oe0QMXhMPu+rF7U8z2U<WiFb^qss25V9klldnP~8C*gb<8eP_Tv!3T2z7WkJV!<^WM3FYj5qAseRX=vi4-vO0WrLJ!Bb8m#A9rUl)+meULn^_;9+dhPY@oK%1yfQI>?R3V;^^bA=l2D&I|wxeioetmjmc*y5L*>)_$KoV|PG<Y~!!9Fl{VPvRNkP1S_H$RX6bnb^kS;ayX8iHtsGimC!S2Ts(dp};8y79-%#ZMhp;QT|sOkJ8h<BJXic6gD|T&PlI7*@-(?y;H6hu_{ibnW)+=nh6?#lsVqrbl%p2m+heT)F_&Y1FRIwv$BZ%<RO097S?p%`ePd@K}Ycl=}yFQM&ItoU$j!LGh-{9lt#}P#XLDY?)&7BLD5Z#l?kv1f3>Hh9o7(j^jSwL*y*eakRAg-NKcNb0>_nYU;$!zpBgC-?kG{lD3Ps<rQ_BKRBu~hM||+Z57{ncj=##1ws!>0`vXq+S=UyRK93>egKQ7r1D2^y_HlAT`w0+gOM*+r@c(jQwi|h_ttCGFG!(O3Sb|(8rfDJTO1duf?j}Su`H$S<nkmV_w;lS*{MhM+Bt!Q#erR=vkB>=nFlv|<B}xha&CD?#g8AU-th_FAT!6;Ha4!iajVFs6jO-fuS`@|Zw+F!l#G*N|4Rb{K6Z5F!5dAHgz)~-=H`C~BciXiMj|n+<ICCg+WaR(n@Ys6I57ZbMTb`(4!=5h`p@d)ttU^$an{3y-J*ZwZtYQh=@|8*pt1=pmhSHB>nlgQeqVpMQroOA-<dvt>fMM?XxV@N=D!<{H*3G{OSbZgBGGt~q@3QKN_JcS&HDYTBOmrEc(kP%*VX2CR-QiHs?VPaUWjqBB=MQHBpEj<mF_OSrSrrGnMiXqMe~xZoB0^F_xe_S?B!Tfk{3mROJNv>GqTay)!8n#wrq=v1rw&wGz~qkB$}Ad&t{*;Xo2TAmTtqac#=&}K}UOgU`m4Fx|U_aoWtqJ$z)4Y^f??jj$tS|9Z#fiQr1iDr2rjJJ0vwNr>cr9i(E2>Gc3c<6iE=7R62tv&A>+o2tcEt=Ya!Ik_3SV3~>MwX|PNhSM2ad06C)2NKg_XMV4g&L}VtDL1-$4<0v~VmsLVY3=2Vm6bcNX(;){J4)#9|MVv4', 'pon_j': 'c$_Vi2~QhG7>55$ixjZ2*Iu8y>%C|1UEBCrAJ{lHD5NE6Xwxb|6~O{RQk1H+q>xllO4XuP3YTLSNE20RD-{(IS}qyrZ|TgEk=ELgo_YOz-_8uj3WC624vymm5r{xSLzZRuD5|2!aH6QHX6QP{upG||&JvCjL^vb>hm076$+GjRD5|FEEc=!g-(~_)L^DZI5D0%&1)-{@!{N}5f~1&*xB^7@D#95`RUF)b(W9y?L(^yh6iD1#{M3Znie+4yE3#_n$o}#_G+kpEhIR5qkY9TC<9ia2uTD>-0Thzt)Sc-EH!R0mMwKcosuGEaK>PgJ>ODzJJQ}VK!D0nadAzo{x%x#Oz+4zEi2yotNE@nvsnut9Rn_>cK2dhMG`QG!-e@%^C7|fKWk~{X+UzXg#0P8Z^D|FAzBXEMTEz4DM;lw)+fNiZVHa|iph1>}g(7#MwA9#aG#VQZC7MIHC@|L7%d5=^KGj>y#kq_DS!mACBxl!uXtr9d=IY!a!-*&x$h4SNa|5QB&)adPJj7^DM`$uN`EzS~XQ#PbFM=41mb64VpJ!sUB5`6eXPb2XX_iTFEOaKgnXO-6ym<L)RwBYt3Rs!GTCG+s>zrB0+jcgslDU;}QjQA%@GKFs`iE|Ou=dAfFhEifI#uhhRV$TpZ@vKOY@ChuKX1lK(<~N~0z>${KHN_%?~aR~%rA_kBXX%)=_{9tP}ok%A%5(){n3zM8fisfDL>$S;Xq`0f2>$v+1r0LLNVD=sg%#=vS}?6sjeIxEKpHZmtgZ~Ok4RX>i6K^{X2zu*!z1&`(JX=Ora-67zTwaQ@bYzYY7jnhyk<E$3_;9{<<%_u%(k}kH<Uw_sPlOYzWv?z~jZ3(aksQ<Bf{D8zX4%t>LQw=9|;gIls@n(4KX<b6ZEp$H%{`q~+}&vhJ)Ow$Dy?svbAy^@p+HTP1J(u-%^byRSSw|Hj9RFVyeeeE%by<+1ONUZ0+ywf~uuTw%(GVNv}0^=oA4_WJfO4|Tiw-x}!;VVy3wyE|Yq*v#R@`RVJQM({35;K^W+BspcEk9P;7>bHOHpIx*9T?8ZOmZ@1u#S{4O<@xRi)zM8092LYvL>OnQgZ;KDV8QXdi}S}WF`LPxQptp68UXL$CvJDRA`H*R{9eo##DO3c2jG{p!&mI3Mb;h9Kr~?)x~3`;(fRH>T{Jvi4C#Ya;$9;fOw_7ZD`lJQ>~?j6o@6qPSa`I6D6r9JjHc-rMFxF=u-_Yz5=Hcli#gk1Vrn7*Sxtpkh$!&Rc4lG}MUv4-Bpk-QKEBio_qv^N3?OPi19Yc2rv#;vBtbwJ(jgoqd*Rl}W>P)Sz(ld=0z$bAgkkI@ir`2%^gojrz(@', 'north': 'c$_tq3sVzU6vsbKQA1t}dGCAo?jy;DY)C=~1QH+#Ng%xB5d##EhuUgutN0|f2*^V~D%utb_^5(9<5U5wIGx&79lu5IChdRkoHM(#zx|(c?#{(948w642!f<20*WMQhGAHi&4)q)K*@ju9Ir?a?FxfK5{DFA6q9EdnxZL+X7T_45P*?`;(1XJ1fJ(0fuRbA6F32#Sa?x1t$gBtE>9{P5B(si;DS;ahM`axK^H_S-ZZUL#;}~g=TU`L-iKx|aRT&#APS2mfFJ-!k)+Zo%?ScW(?FE$|AEj@l)X-o2fV-m$dLquND`DaB^)fNe27%;(lr8L?TOL22v|m`69~@1bFB`SljB$>??<s5pt<<ucXfbLDENqNxPGCU<Lf8p&PY5ogM9-*9GuOCoOTW{6sF9Bbu@(le{629AJF-|z)2=?<3<bM`)<sC8-SGpQ5FDi&&<vCxn&8^%Ff{g-8geO#1GFee9kbmGFRAOa&{`ruuU`b{SLV<%!M2HSl@}<{QOMDldcEK*1_=~UtT`#JheO%w%7X$?GlN_YvnW*pIaDc&z|n%f>ACsmYbQsIo;tHOw(|X@K<5a-(4M*#_#6JdX}!pgwh|GxqGXdX0kslpH28>PKc(1EbHr=UOpi;B^lHRF_ehj+_>(sPi;*Ou5SL+0qqDpwQ_IcLh8)Q`nZFUD7-S=oTwyx^^Mchr;?Q2VMI|Y)Bp41M*~*J%9BTro~&nC#^b`{t2;Xv+ZLxbANJQ?TsrFlv1F9954-r2ca|D#o**Nzmd^VxUT(*Y&h`Dh-3M7zI@%v5N6zGayWSG*dc1ROcKhkhDQhqhunw(Vx;{H}dqyVwo=l@f>R-Hb%T+3D{;@X|ivZ9)(2Uzmt@|rZ^H*;kw6yQ+Js&Xz;y!cs{?6?r`px#&m^~P9SP{AU$^@;C?Y>_kk;*R!Dbp#GRIk11LX21c+{=s~985E0xS^IoQ@wHtKe0JU(|(l1OG$G4lF@$WuTPUE&UCWh9Q9jzp1$7?Xyol5H+B!+t$WQC^^r)0O{*)x+-{LF*u8bF!BR@wIa%J?^6RGwM8??(ktAHtKI}hpXvQ8_v>kkW)20!^k=kkoA^o-zolaxq+@2F-VOty-d3M!l`2L@J0Ys~xx?n^MV^h6rD4xs4w%)ycdmcxCuS(K3&s3_^7>!{TGch(Aww%xHZUuFv)a94YuVl{s{wjiCT8(EJPYxx2x&LKN?#1nhK_{{$3$MD2hqOA4TBAiqkC$1N-mQ6bp`;b5TzviahmWtLhM2#^eJ#*h6RBg=Dx_)a<$_nusKO8T7CQZIQ&F)-KQ<tI<{lJP!QQ_1a(!vT)#Z)hQqY{RN+Y)7!-q9Cr=v(0pS(Aw;>aWN<%dsJJM>zcg&ZDA;aYW(F5K6f?MXTHYHg_+txLs$%6Npby8~5K?jxTaDn<>(l1vq=Y&>?T$l#P*$9qJBXeVuT*<+dRuA}ivS*(a9;;|am=&T8as)CgjBFQo)vsmu&2xfy`qf(bRT&|8zKuL(4?&|68Jlfvc(%h6t#H00*a7}e}l|ohc{XTCwggmm_T~_7-h~DIINuKVuwusr&ou|@GsbpiUKtZNJdA$ncb}JNI5<F)lmxMNSw71kJ)6FSZT(lt)uB{1G2Lly;pU>-qfLw5q@^U(z4hLLNCQ5{-3_Qh9c!*l9R*S`Evso+_v)NLRSy3UHO^TFkvHT1BdPY$'})
_ROW_FEATURES['kan_cn']='c$_`ZYf};d6b9fwQjM0CUC_!)DUD=#!C+yzEi5c6H$k}z2r4A3OU3}Z8v{ya${GmnW;Iz;+Eim>GewhG>C~9^Ut0Unne*+LbIzQ1%<0GO5G0k!<`Y;P$K!Dv3uc&=M-0obuHhI-Q52EFZzrRZajvkj$Q%b1hGpH+6v1I~NUCs!CviOHM&R)UmSu|%icBy`5Cln%0Y((Cg>Q|T#Y#|qtH?0r{0tpQb4HOv(sTk)n#_>Ulu4mLj9FplbJMXjK@#aCqRMAwpuAV?%9lzrdT54Wm-4x2iW|LyE0G5|nW$Tzpv&bFrN05iij}!sBt=n)<b=pdPlKJE_IzoX$y$s)oiI>b%mv0Lr;-UvH&&vD1^jCYY<Z<zD6+IgJY8Av`P`lnXSaU7Qu19DC`Rs;AI5E{Z3OANOV3zMR;RT`NG`LK!Zfvz@p`?X5#UN&hdvx|nq9$wx?^nl@gw)dQY8q=H4gGsLDddhtpgTsD1`C{m!3W=%hmosuL?4XWUHI$HuZqTVh)8yuS@CG7cXf+&x8cgk!zKql`7c^S<EJ*KN1oM@!3~z=Ovk_Xo7hAJOw}bnrenPGx)=!XiIbC-RA1zni|FWBN0i@>)mXV!e}t`dwgC8zl;6!`Ezx?D?K&*yjluYf6<o!LqCf8hP|4G@lRXZ+lx1@Jk8q++1Yn{zZWlvQ9YvbdaNy7tKWBa--u7v<1Z2Wz3TqK{v1!F*Xgt#4|G2D<LB;9nRmP)`el84|KQu!uKz5k(`sS2OLGR>sb&gnqwN01=I=jy>n;O!xe?OBu*T^aXl_jp@NyenzFA`9;A7mGErbPi*VGy{<Z#$wUR~`m-+M_7`0xoSt*uk8@4bdk^gt?=eQ3~z+yt6VgY`#GT{w5*R9#Kq^xB6quT`Ot4-VS66ism3$%}m*?HxiH|H$$B27YHvyIdyYvOf%}A5p`I4%TQOkl%8-wed`|SO$Xs1U>v%3#+*^N~Mz92TG+}ON<6i4oL(3CvN7D0N^h()pC9'
_ROW_FEATURES.update({'riichi_cn': 'c$_7Y`BRb!7{~vaW_QQZL`l)qOpT0NP!2id2494i`$fQmBT$e-QPD6pK;<Z1@u<d))yytkvvDkUcG|49vaFodHTTDTX`kPona}fip83wx8=sn+kNXo-0VQa#yFDI{*V}#7Vz=4scALpGluRb#iA=>al}KnHNB^x*VE8&D*E@YapBLtRovj(#ZqYi!FgG?H4NoL8a58z5qtdht1V=lqO10D7<%M~8z-hACtd>@dt|tPEM;u_2c_0RFf*ZD`(dZ0Mw(GU#uC5I0@wnY)Ib_hQ6*7C@Xe=J@5lRhWY43O}bC6goH~YtD0!Bld#bkGRGea&lmn)P=C2C)Acp@25ibJXEBB9njG7*a_jW(BiaB9M&2iYu+tli~yyDV~rL?{qQY`ufSqoG!g_s+uYPDsX)bw*-FPj64?=1i(f(;)GhI1Mc}vlfK>?T`k9JiYyH4VP`4`E_wAoxUAZu)Sl}K;J-ec6K(bt5>FG`WggwNT%%eIL$f*1cAbOu4&}%@`II!50>sPjj@}o_CPS2nwd$(m6Xnf^n#rt1;DO;ho@EBNT>1CzR9J>PwwBm)?rjBn)qaXlhr#kl}b&I*{I;$%F4<(vrgq3>hQbTRB}>#YVq;Y)s1yOjc=5ZF*WptM!?~TPEJk+xn#}!Z|m#pt6q|IxZBm|G(%Q8UDeXwHn_Dc!nCYygjpnUW24mNjo-R80nkH_Uu^&W@=*-LwDxrd{dSGj)550^ap=xhQ=v9i`onG%&yq^SJ;6jWF+vA7cHX?%iU3j(hHCH!?aiR2y~U_i3aZ2Jypfl&^)Cl^u?(?D*f$c7$D%T<cI?fj-!k(2<v0`H++l<a#%6;apyKe0pRD!z==;ONi7KX$&vy<+hOgfkpqKmhHtubHK0N$-k4Q6{jLi_Flc2GeYBxWJ1_0xyZ~t5?XYu)byT>00MI30|>#tF+cmMeKc(sPo+-!h!I^YsD!eqSK>v;GizJGG$DrNDw4ZVY-(XmlJVQoK#12#`ij<#fF;$}#%(}LLQxt~i#d%Fe>5ZL?o04iZ{IE?U((V_mXI_xh=qG21RyQxT=5|(RJwBo?N8^L&c81G5%>~76b@`}(@bf3@N;jjtvD~Z6fql1Sw+Leo_3V}wg5*A5z{$yrjHct*dZjW%$MLF5oXDdpa4u>7Yp$d5ePrn=;ecavIUK=H#I7$WXLi*cOK>=#^uK^jZu&}J61etw0uh?<*s<s$yntpq9y!SjkKfUn$)8ES^l(6wU`@^^1tTPC}FIBq2cb`66nf7q<khXRUIXCof|Ml{)sQg?W0$Cx6{*geEB<Be)PSSGQ_~PoLN3(Yplk*R@cQ%+m39-VWAFD(HTtUt`9Ic*JSCV^{V$QoFA)ZleynnTpu<<UJA@Y$qh{8)GYGD=$QCU`k%rB~{<;k^LwMr=y5YJ^H7$RO()<rI}<jm<@)cLZ~3zcQLKb$&sI#-UVsV~p3Q|t6vI25Hq-ULW_RF;6xW8+b0bBiw%DYdn=6f(I6jmXI_LsTO#6DmtMaNuecsA!TkO5vvx@VN~f7L!4(qt?~cQYhpa5{ZZ}FGZvCs!Iv^7@6w3S_Z%mD}vSB1~#jnL8oP4@^_ek$K$YA>=l$8;1^Vb%8VNLU(L&?>*+M=cQZ^A2?RVYLt`-*^nXv`p<V', 'ron_cn': 'c$`Jjc~hEK6bIn%k*3;c5)|+Sl>KF2MR18(G%V4YRL#VNfG8l*s>Fpwjfh|(E}*gr3fiQjlXPNi8;xmNC1Z>xDw0m8GyM*|FLtKCzn^>N+;h&Oxo~X7KNN_JG&kwZR=cH+Dbd-72kRJBJw5I16X9?u7(x;R35CNNo!PnY*fHs8Yi#Ws8X7e6iaUlKj?n>`q@$~)&kNj~|Lj316kb?RHfv0-v8n!UwWiN%8#Ku{#xa-6?RMT~skOQhA8^y--m}`sBc-O!&^r_9)M-sNo6T6nZ5j7~OpMpltM8ee(}7^n=Ny~%2mkBnJI%fJq1pI|LEmM!wTXBJj}OG_=@hZ#cg)Vo`8oHnb#T-(A4n(IZ0PQ{xFYlIx^A0M!0(y|WkR9ALk=vY(ZvtkJxU&nTdEzNm<t5_et*DVcRU&o$Cj)u-L`77Za(PHw~jAGn+O7WVFO221+yz_ZgT0hqn=ry1O9Hus4Em-UY^mLER9q_rJPM5*`KX+mQV<7z8erl)jR4O?JcK2cs$|ry82CKhif(#kH<otEqddf5;l!Zqj_FDe;P3f#-l2(VS3i*_4=#~xuvtE_GX!^d+<p#7K<;1yVQ+$?={>mqm$ID8?V;aI#lr=t?qbiaWNWQbi<tMWyMlyQBkkm7X^vT>uYKn)wP8LiRGuQt<9I;Q(D*8pTBr!^{%b0u695iDbSL_Ld#$<5?NS?%-pZjX=@l{_43<y@7}$BNF;l<x3*py%N92_UOg>`#Az)SkGMj}-a@YCmgXx2se5y0H<3vAILwljot@tt#HQEV+nW}MR#b#&k;pj}41zuQ2h@#x=+3j<&5gYe`+M#l(`@3y-l`~nF0s3_D8L9MX)P4?jn6!Bj?GOOny+HoetrG;Zs_CT;o<xDe{3fX4;Ju>xBDM<%~&)aV4wv8t-e*?<D41M+`ooyAFjx2N*o;@AD<k*(Z-LCewI294i66A^kPYA&FAsj%p>4p#(L`OtI4QKU$fRulF8)h$uD(i+vnt7=f=^|=TGnBEQ|nPHiyfc^3F`U2DG&*mGU|(8)f@+dYVd|#!Ip?*~`fj|4MZ6aJ!Y6ozLfSDcF2QfurA`uB)k1DHU=#`?4`{n)>qP%f8|Q0lp~y;b@7AZFpImolEBMxO5CE2al`$w(8a`l|rGA->f9k)`3nX|Jp0cl}MRcR87N0?120N#O882Y#4(=q47W~mC7`)U|#m5Qkw(z<i}D}p;W@m&CEQ9rDWjP95#!^Vv?}ASfZj*Ar@8uU0HFX_#$_5T5`TVm8{M}1}<PR3EyNB5zAmOU@8I1#|eo-JXD70>(|OTnORvG=kEUb_k#?!NQjJt!(bp7rqgL8Ob!ZzXQ7EiN?|$BSIe)I3TagCCGq}0=JO0bm<Z^D$z;GVjY_3ba3~ZCgDIi0_yjcPD$r%6CE#Qw1>a2kuKWr{FenWQ14|~8Ncp)aG?YU`lc=NuVH(S%$Wd`J3i#)8(@nzwQz*a^3kvcHP#zAKLnp#$iY$%655d+2JYr@>9?Uqyz@A||9tQ$pN{hu1RVG8OTP#8@1er7){=YIYjS&t(P+s1@2hCF{'})
# zh-CN self-draw label, normalized from a verified operation-8 failure crop.
_ROW_FEATURES["tsumo_cn"]='c-lSE>r>Kc6bJA>qVh&rTKNMJl>1FUuF6$F@h+)oS|lhUhFXe%a*>;YC}JuQa#3^BDBISt+S=CLt!<}mtl4qgoo0Kn(~E8P57-~=%$}KN=6P{G=X+k9)T%3$PN#Q#;jOPyE^VLD?r<+{M64#W*<!IwPEK48rc$Y7rc&#fUjls5;JkHZYdgIY3T$mSHR{nx`?S+DGv_jz%pf$I43p7JYt(D?#}dgzBAHCY6A71lL_h9WO9VX$@6}f2gxl?QI$dtp#JI^krs`Ddd|*>Ns%Mn5^^q@u>zN^|>b4=Z+rQ#*^>avMp#c;bH9lrCULunz3g4W?6ZT2iT>`o(`QNI^<egw=hqlLLPc3PL#2R@ychu!{IvsZ1;P3#e@`|urSw&&=nAlRIp5C|!<|Z?HZY^ECrtY2aZ-i^{wQ6k}scCu|WageWrGijz86aV)m*u1?LYr+;N)%bwKnK=(d_p@sVV@565@Z908wNIAH|dzR4Xdsw>#*&1V+B%Rv$im5Z_dn^RW$iZY%RVPkB1hVqaLp}s3TU7n5U+?30R_7JFHVr*bHL)pvT>Y6uSLxqcN};=&2#qug2r?M10NVp0xRVAs0<(@wzN3q2@*xnck%uo}20?$h?7hy+{|l<&$-;gh%kSI{VU$$rX)8;xV7yw-9M1kC=Nz6lA3>79GLy2f^_|vUzzqbaS+8>UMx<T@Nr3HQK(8da1&DYjGnPG|xstG%g#5uRs?;RU4b(Dz-OZR-#mqSUkujlndPbUGbD(B|#BI)nbuY<@LrRi)Me)f#D)$uCPM@9oXKEu_X)EK5Xsk=H^y_q3DKDD;+oMWpj7>N|+*%P#_&N`xh52!S%7y=IZE!2fMc_ZtU)cNlnh_7L<K6wUb^C`1ys1!S&?<Ze%}<CJO}uKEJ`>3547$sUc)9$&h~dFeMq^+grsp+UC?H40-F_Z}yUA0-(FUe?K<=_*tNYBH;6QJbwH1?7aVWLS1&fSQs1Z<iQ+IpN7k7J@!FSSs`=x*;BKQd9i(TShMi$^JMi!7N1vDS;-aHoG!=8ay#0BwM3e@K%wX0U<EEzb+pPU=S7cy*k)F%sZ*WSt-J2-N?0KgBwP-MV>0yX4F)0BRrlzp7yG`7+1Ib5P)<v84GNIQetvoVYynNO@#1?&Z~ypmu)2`I;jm~d_LXZoqienaGt+%=`0ntnbMEjkQN(JNqk*v(Zx5fdA*b_@*S<S^vg$StSuBWRHX9E|QLHmdtC8hKl%J%3d2na8diMBu^8&Mhdd~3X=;-JP_6$uMSbKMTkDi~CbGk6Eh)jh80D5U<!9AhpLqj;qB(nrsvi0%f-3#<O1pe`dqrLa9bmP7$x$pO1ccOiS+_MGei{Mx&0LAHt)ID9D;(SkUCAWJ%9{up?(;h&Qlh0h<zt{TeXi-*Npn3mBjn-^G>MzPE1c1_FXeqI)vs0;5Hk=dKbgL14|1Y0E|NW>4Un@rC5yr#E?^tA|^Udz1yi+F#=|4iKtP3zS28D!!MxkhCV<3>z@UwZ@y&wKLzM4yyO2o8+{NbZlvd!Oqv?H?5XXgsP{`0T+#e5VNT?PQk4h5aUf|0~L29_#9LHZVYAxMz~yizWZ+ft9zY8bg^u%#!UaFQaFrey&rR2d9tZ)?QE$><76Q&VF@y%dq1omIpWi$y{{pIv+^8<Ld;fm3Ki$jQ9?tenD=5Ev2$Ln7NQweU&o3Ph=-p}tODD`8Sue6diFxg0KwQcfcg%c<0I3IT&BV2aP>1IQ8pC_%TkipvmW0*)xHtF4hqGpm6HBpf!A!JyM=AR&`TL;@a<!(mFxFbDuBMrm3kXcD2ABl|)?lZgQdi^-_?pMVC3!(p))3>sYug~Cz)0vM8nqy'
# zh-CN skip ("跳过") and pon ("碰") labels from verified Simplified Chinese Majsoul frame.
_ROW_FEATURES["pass_cn"]='c-lQw3s)0I6#h}<O?Ef)+MS)<O*Zd$2tf!jXn?8+iXox`wvvjr2u)Rjdc+3sbwDb$YCYIPZL0<TPiK?TZ)Wb^Gv~W^zH|288>EB~S>^`g&PJFYWF3ySXBkCR38swpM*#3y+t&d&cG{3S7PR>?R+w5!0iSe?WAA^uB#M%?Fp`<35FS*@LhHW66gyw6a4@DQR8>`M-5@Nh7N4<ludXqT@HZhiPAu!19yAQo^cw^-%2i=mVVbJQD$AGz0?4S!qtySjBSkS7(I7xtHitFjYx8yfAk%QLc)oTD`Wa-9DjoR%K~;|5oT|>%SDSH)+Zj|%qde%F=347{L!~&obQUQt2ZyLCDpAqZ^{M_yy-qZOuoj7N*$Pqh*6f+aYFQKodUFO+?C9#U6Q2xaKR&ZjzZ_mVFJf6w<$Lonsvsz{Mrvk0=@Ux{adJ=q*w@u%BXInJ?3YJ2tCiStK~IJW%lGtTC=k7Xww9kRn3Atr!(#@j5bAch5YDaSAeeZ1E}On_ZFzld9A$FZOi1v!1+u-peoYm?)DOlmjNR6v!GLK}c~nQ*@RRBKQhlWKXloLsGwE~!xtt#G)Ar?<8Li!W7%ZySrlCL8!yq1<$tJI#Z7tW%RT4_$)j6C>rIHE1$KeuBtT&q%jj^?6czpV*(JlHka`NjJk2C6z&C8Pu->)u3AHE*J$z&oPi(seId-3JdY7iO^7ef!W?-pPTLix_l^O}Sf@1*aY9&Od4o3D#<G9HUY!iLA;-hDS`=CbwOntyiV{iE`CA%e1%(IKzgeAfS9wzc5zd%cs^<IxcFn<jL+cYnLRaChz5n}J|1e`8`|r$l3t5UiTo+S}6ot+}z8dmpy~;YdhvbrV1HxbEEj`NnW%<%yn5cmbIGI3Z!5D4ksCsXhtkd)e6Tr$0AT7BIXvo1|&LdEwcr;Z1B$iRC`ghgbfZ7f5xkIQFWDOtD)K$(8-j4ImNXw%H-C2=|-!rv=~DTbg&O*&jRg_DhQj{qq}pd$&fi0hzZ(Z0pnYAsxYPdp9Do;`{XymW(Tm;^E)-e);gv!TwhQLec5Xz5VxFj~C~c?tl35ZW2%lN*;&9OK=`XV^G$Lad~`w|KRZO^E67w8P*Hak9hRK!Qs)-9~DVOqG-3-To93LWhfpkmIou44lQo(Gy-}il}ZFCl5^i~ef)BCbac2G;&j1jv$+8b6)LAs4V6oS13e)ERX<UZ{O3d>(P%({M(>rEe;<5qD6-dK_jtQS031qr=p<+N_Z51x@vs?AB%;x9C>Zbuf&qiV@Wr`HAw;}(o73uUNe&GT76(rB74p1fxsbR;=8ewVNmZF{Pym3!pkTK-_+Sym!hn@J-;>LvQwgg`f@Z*Pa57aCnNK@wq$p4loer14=|V5p(N1lZl%*rkPEFfn1R(^Su_br~Q4j?0zh^4z82'
_ROW_FEATURES["pon_cn"]='c-m!>>rc~A7{>oEk=@#^=bZMmUAy(R({%$!5Qe2}Ojy?qMT|y?h5#DPNJt2oc!?6_B8be4fFKZWsL?;hV$=`%`|v&=etEt;c}GV6WmpQwAO_JW%a8s?S&mQ$gIJWsmA{Ps&JiU_!BYva=T$1+FDjK%an!4p%0`Sr0;B?2{e$PZM%S>HW)X?gNI-N92)^%EtG`aQpI|G)_7fpVBau6mwE*9*)q@yB8i?|<w}L7s@(cxqdaXWIA1if9Qr-m>jVeEz;|&<dI1NRA%<m>CAolkI6V&y-C+j!jsv$_2Wso%F*-){rE<B$XV*ISPw6$_Ii&91cBT+S-lHBv)#n$%9FiqJjE3NjM?R7tHnQ3BK#2LyZ7T4BV*O(YXRyTI`Ud`XMQ9hfoh-tX4i*gs5a}q=H_ujrc+!{eFm+Q`0X+zgtx5z2uJ9AS`bLX(#`fxDA8ihiRn7XEEt~&^C?|(Qvx_oQzUSaX=>qi^|gs!x%YiiPQvUu_1!~3mXwS?r2=H0c)=_y^dH8qt~ob#x5bX;4SVIsY`?)}L-%TG=|&q7;GDzcnMU7IhD+Z!Z|A6^+hE;W{y-+yfr+mI8YAPj78UfBHBV8g|u>4n|ir%k6YInJ4OQWUUI+rJp|KFu?zxmSGI_P48{5QR7v6OreP%mfsL#!$rETXl|iCw6Wplf|WH(@G+RKu;W)gFJ|ZQms{I_vGl?<FSeR2S2`ChdPQ6<m^J4kAn12qmjAvxOGycS$O&V_k#gRqR!>}L_mhC<unf<fTQa~B`Pj2?0cdd&1HKKpRqWYN}Co*@-{FzS>w38Afs@`%GwE0C&W-Bj5STvF-`M|p3oAJ&S2o6VJITz5d=Vxf`^TS!wh0N&vvLO<#Y?oA;`uVnmSdXP-kE|&YbxPDjQq!'
_ROW_FEATURES["hora_cn"]='c-l?Q=}*&e7zgk_NmNAGIM%i6)^qK)uFwwF(G496GR8I7#wMqV%4I|(7(u3xAPhNtp%9tCG=!lTQSl%{&OiheU)wG*@%!rc<df(7d#b7u2?{!QT@@kvrT2NY3dS)g3q)~`oN9jwmR;M_Xf+3<sSpHYRY_Vc$6t)*UT$frHSs}dx&X<l0YH?fsi~>1bs@GZZEcMVS`i5Ps*5y|;xGVVq}S^WmSIA$+<z;eC5qfmchCh(N^_PRJ?ZlWDsaA(g{b!SqHIi~MQm=X#VU#{#fYrG)~BZ}S{1<bg!+4$dBLUEAt<8NQXGjD1nMrrB%mfPv=2WX9;&C9j+?&HOC|1_t8EROE?94uth9S{YHDKec4e-yF7$AqzwiG2z6YT$0VgoCr|;?X^z_V#!`?g6TUgTCJMd_9?8$hz&*^OF8lRnCm>+l;9cJ^yaHJE#SV#M_7n9w^43a;-v=ocQ=Dj^{9+wqCtxL1+ror&5<!G}WpwH>bCdU_7SKrOWJ}yi(knXo1BFk%QYo9;O-C(GKVw}#N`1*D%`el86eKmaTeLNoDkn;Wew|>&;wS%QA8zZzWy1B8j85!H!-QC$-o1LCrdF{bP4=v7YZH5SPVLN<xw6Y<7aPX$X#qnk<hwyY6Ik>g=`Cb*jvegLVu<_CUk3qy_%eUtXf&q3i(f$4B<&)RHZ3n3W2a~(Fd>Iv3#$+<05Xj~&?X5TG#o`A$eiKKFq#)`zMhj~o2n5yV(54{|V|aOVw136O5k|pC@vK%O69A|jIT%iuu>Qkehn=(qMM;A}4?_vc%FN6u;H?h3*%kl&JEXVi<VsMjmMJ4WUCEepScAz<M~?r@8wKQ_Wk{w_D2xW0){_?E&d=i&p4EYgwaj#-LXno5dX}arlEBTZJu>IRb0JltQmIHwOHD~hIU^B<BAAt=Y21R#jq=u6Ns^OKpOQ#E1?6l)wl+hl{Etp1B_*y@t5sQQAVZn>OQz&gvL&7P3p2}k76'
try:
    from scipy.signal import fftconvolve
except ImportError:
    fftconvolve = None  # type: ignore[assignment]

_ROW_FEATURES["reach_gold_cn"] = 'c$}q^(UAlp2t>`qOvr>x$b?MDgiQFn2HhFQaqr`<>uUB&dC;H=Lj-ZVq}t9}*5$y-H*QgJNuJYw6;FM!10iF_-xjlgOntb0ankD_E>mb}gg;95XV$SMlqFlITUW&_RcWO{AC@GQ`?uD#nPM(n8@*FeRbs^Fcjb@}G3#K<jG#NxTJP<k^dYLcfjJj8=!g+vku+u7yoJnJoKIZMqOzK8r>^c;p*WU9GBJl#_gyzkK|NlGaLvlX)dlHqum%@Q9w!dhq$h})Xu{fXG)LYf!Z0e`xt`bnTMN#xQL4U36^sjJ@!|@i0x81j-Y728W9n_Q)GH<kC!(WfalIIM`>giHC`Qbbj=3X8T?E;=4@J|CN;U&qGHr%o!LrT0KS0HpXq~^QcsiZdk&E$pbG@GIy|QMMa$Kh&nvE`Fd%UInx`0!g108KYvR{vJ<{8JwmJPV$*5c<gucxc64sN;f^IbQ}!u?D9uaZA<|JM(m{t$)'

@lru_cache(maxsize=48)
def _row_template(key,sz):
    import base64,zlib
    data=zlib.decompress(base64.b85decode(_ROW_FEATURES[key]))
    mat=np.frombuffer(data,np.uint8).reshape(28,-1)
    if sz!=1:
        mat=ndimage.zoom(mat,sz,order=1)
    mat=mat.astype(np.float32)
    mat-=mat.mean()
    return mat/np.linalg.norm(mat)

def _match_word(gray,key,return_margin=False):
    # Window-normalized cross correlation. Local mean removes uniform illumination.
    integ=lambda a: np.pad(a.astype(np.float64).cumsum(0).cumsum(1),((1,0),(1,0)))
    S,Q=integ(gray),integ(gray*gray)
    best=(-1,None,None,0.0)
    for sz in (1.,.92,1.08):
        tpl=_row_template(key,sz)
        h,w=tpl.shape
        if h>gray.shape[0] or w>gray.shape[1]:
            continue
        sums=lambda t:t[h:,w:]+t[:-h,:-w]-t[:-h,w:]-t[h:,:-w]
        var=sums(Q)-sums(S)**2/(h*w)
        cc=fftconvolve(gray,tpl[::-1,::-1],mode='valid')/np.sqrt(np.maximum(var,1.))
        cc[var<15**2*h*w]=-1
        iy,ix=np.unravel_index(cc.argmax(),cc.shape)
        peak=float(cc[iy,ix])
        other=cc.copy()
        other[max(0,iy-17):iy+18,max(0,ix-35):ix+36]=-1
        second=float(other.max()) if other.size else -1.0
        if peak>=.85 and second>=.85:
            return (-2,None,None,0.0) if return_margin else (-2,None,None)
        if peak>best[0]:
            best=(min(1.,peak),float(ix+w/2),float(iy+h/2),max(0.0,peak-max(0.0,second)))
        if best[0]>.955:
            break
    return best if return_margin else best[:3]


def _win_ok(intent,word):
    k=str(intent).lower().split(':')[0]
    if k=='hora':
        return True
    return word.lower() in (('ron','hora_cn','ロン','荣','榮','荣和','榮和','和') if k=='ron' else ('tsumo','ツモ','自摸','self draw','self-draw'))

def _kyushu_row(rgb,anchor,sx,sy,threshold):
    # The cancel anchor only proposes search regions. A colored base AND
    # independently recognizable localized text must identify one target.
    ax,ay=anchor["client_xy"]
    h,w=rgb.shape[:2]
    hits=[]
    for col,row in ((1,0),(2,0),(3,0),(0,1),(1,1),(2,1)):
        x,y=round(ax-col*338*sx),round(ay-row*158*sy)
        dx,dy=round(141*sx),round(59*sy)
        if x<dx or x+dx>w or y<dy or y+dy>h:
            continue
        strip=rgb[y+round(38*sy):y+dy,x-dx:x+dx]
        fraction=float(((np.ptp(strip,axis=2)>42)&(strip.max(2)>80)).mean())
        sr,sg,sb=strip[:,:,0].astype(np.int16),strip[:,:,1].astype(np.int16),strip[:,:,2].astype(np.int16)
        purple_frac=float((((sr-sg)>=10)&((sb-sg)>=10)&(strip.max(2)>80)).mean())
        if fraction<.32 and purple_frac<.35:
            continue
        patch=rgb[y-dy:y+round(38*sy),x-dx:x+dx]
        rim=ndimage.maximum_filter(patch.max(2)<92,size=max(3,round(12*sy)))
        min_margin=.002 if purple_frac>=.35 else .045
        for ink in (patch.min(2)>150,(patch.max(2)>184)&(patch.mean(2)>142)):
            labels,_=ndimage.label(ink&rim)
            mask=(labels>0)&(np.bincount(labels.ravel())[labels]>=max(3,round(5*sx*sy)))
            if not .015<mask.mean()<.44:
                continue
            try:
                label,score,margin,word=_match_hash(mask.astype(np.uint8)*255)
            except ValueError:
                continue
            if label=="ryukyoku" and score>=threshold and margin>=min_margin:
                hits.append(dict(verification_status="verified",intent=label,visual_state=label,
                    glyph=word,cv_method="row_kyushu_glyph",cv_score=min(score,anchor["cv_score"]),
                    color_fraction=max(fraction,purple_frac),client_xy=(x,y),target_bbox=(x-dx,y-dy,x+dx,y+dy),
                    pass_anchor=(ax,ay)))
                break
    if len(hits)==1:
        return hits[0]
    return dict(verification_status="rejected",intent="ryukyoku",
                reason="duplicate_label" if hits else "claim_missing_or_ambiguous")

def _read_row(rgb,intent,threshold):
    key=_intent(intent)
    h,w=rgb.shape[:2]
    base=min(h/1272,w/2261)
    def reject(reason):
        return dict(verification_status='rejected',intent=key,reason=reason)
    if base<.32:
        return None
    for sx,sy in dict.fromkeys(((base,base),(w/2337,h/1272))):
        def band(x,y,X,Y):
            l,t=max(0,round(x)),max(0,round(y))
            r,b=min(w,round(X)),min(h,round(Y))
            im=Image.fromarray(rgb[t:b,l:r]).convert('L').resize((round((r-l)/(4*sx)),round((b-t)/(4*sy))),Image.Resampling.BILINEAR)
            gray=np.asarray(im,np.float32)
            def match(k):
                score,u,v,margin=_match_word(gray,k,return_margin=True)
                # 单字/彩色鸣牌按钮（如默认深蓝桌布下的「吃」）在深色桌布上灰阶 NCC 会略降至 0.68-0.74，
                # 仅在峰值唯一性（margin>=0.22）且彩色底座强命中（ratio>=0.75）双校验通过时放宽灰阶下限。
                dark_floor=max(.74,threshold-.11) if k in ('pass','pass_cn','skip_j') else max(.66,threshold-.19)
                if k in ("riichi","ron","tsumo") and score!=-2:
                    alt=_match_word(gray,k+"_cn",return_margin=True)
                    if alt[0]==-2 or (min(score,alt[0])>=threshold and
                            max(abs(u-alt[1]),abs(v-alt[2]))>7):
                        return reject("duplicate_label")
                    if alt[0]>score:
                        score,u,v,margin=alt
                if score==-2:
                    return reject('duplicate_label')
                if score<dark_floor:
                    return None
                px,py=round(l+u*(r-l)/im.width),round(t+v*(b-t)/im.height)
                left,right=round(px-116*sx),round(px+116*sx)
                patch=rgb[round(py+38*sy):round(py+58*sy),left:right].astype(np.int16)
                if not patch.size:
                    return reject('out_of_bounds')
                R,G,B=patch.transpose(2,0,1)
                if k in ('pass','pass_cn','skip_j'):
                    mask=(np.ptp(patch,axis=2)<43)&(patch.max(2)<155)
                elif k=='chi':
                    mask=(G-R>23)&(G-B>4)&(G>48)
                elif k in ('pon','pon_cn','pon_j'):
                    mask=(B-R>36)&(B-G>9)&(B>65)
                elif k in ('kan','kan_cn','north'):
                    mask=(R-G>22)&(B-G>12)
                elif k=='riichi':
                    mask=(R-G>24)&(G-B>14)
                else:
                    mask=(R-G>30)&(R-B>20)
                ratio=float(mask.mean())
                if score<threshold:
                    # Dark table mats reduce outer-border NCC slightly; accept only when
                    # peak is uniquely separated AND chroma strip confirmation is very strong.
                    strict_ratio=.80 if k in ('pass','pass_cn','skip_j') else (.75 if score<.74 else .70)
                    min_margin=.22 if score<.74 else .15
                    if ratio<strict_ratio or margin<min_margin:
                        return None
                    bonus=.06 if (k not in ('pass','pass_cn','skip_j') and ratio>=.75 and margin>=.22) else 0.0
                    effective_score=min(.92,max(score,score+.11*ratio+bonus))
                    if effective_score<threshold:
                        return None
                else:
                    if ratio<(.52 if k in ('pass','pass_cn','skip_j') else .35):
                        return reject('chroma_conflict_'+k)
                    effective_score=score
                return dict(verification_status='verified',intent=key,visual_state=key,glyph=k,
                            cv_method='row_ncc',cv_score=effective_score,raw_ncc=score,color_fraction=ratio,
                            client_xy=(px,py),target_bbox=(left,round(py-54*sy),right,round(py+58*sy)))
            return match
        def _action_hue_mask(arr, tk):
            R, G, B = arr.transpose(2, 0, 1)
            if tk == 'chi':
                return (G - R > 23) & (G - B > 4) & (G > 48)
            if tk == 'pon':
                return (B - R > 36) & (B - G > 9) & (B > 65)
            if tk in ('kan', 'north', 'ryukyoku'):
                # Purple/violet button hue; reject pale pink skin/anime hair (high G / R >> B).
                return (R - G > 22) & (B - G > 18) & (B > R - 28) & (G < 145)
            if tk == 'riichi':
                return (R - G > 42) & (G - B > 12) & (R - B > 78)
            if tk == 'hora':
                return (R - G > 45) & (R - B > 35) & (R > 95) & (G < 115) & (G - B < 10)
            return None

        def _slot_color_fallback(target_key, anc_xy):
            """Language-agnostic fallback across zh-Hans / zh-Hant / ja / en using Majsoul's fixed
            relative action-bar geometry + unique per-action trapezoid base color + outlined glyph ink."""
            if target_key == 'pass':
                slots = ((0, 0),)
                ax0, ay0 = w / 2 + 400 * sx, h / 2 + 322 * sy
            else:
                slots = ((1, 0), (2, 0), (3, 0), (0, 1), (1, 1), (2, 1))
                ax0, ay0 = anc_xy
            matched_slots = []
            for col, row in slots:
                cx_s = round(ax0 - col * 338 * sx)
                cy_s = round(ay0 - row * 158 * sy)
                left_s, right_s = round(cx_s - 116 * sx), round(cx_s + 116 * sx)
                top_s, bot_s = round(cy_s - 54 * sy), round(cy_s + 58 * sy)
                if left_s < 0 or right_s > w or top_s < 0 or bot_s > h:
                    continue
                if target_key == 'pass':
                    strip = rgb[round(cy_s + 38 * sy) : bot_s, left_s:right_s].astype(np.int16)
                else:
                    strip = rgb[
                        round(cy_s + 36 * sy) : round(cy_s + 56 * sy),
                        round(cx_s - 78 * sx) : round(cx_s + 78 * sx),
                    ].astype(np.int16)
                if not strip.size:
                    continue
                if target_key == 'pass':
                    R, G, B = strip.transpose(2, 0, 1)
                    c_mask = (np.ptp(strip, axis=2) < 45) & (strip.max(2) < 155)
                    blue_m = (B - R > 35) & (B - G > 12) & (B > 80)
                    c_ratio = float(c_mask.mean())
                    if c_ratio < 0.72 or float(blue_m.mean()) > 0.08:
                        continue
                else:
                    strip_mask = _action_hue_mask(strip, target_key)
                    if strip_mask is None:
                        continue
                    c_ratio = float(strip_mask.mean())
                    min_strip = {
                        'chi': 0.62,
                        'pon': 0.62,
                        'kan': 0.58,
                        'north': 0.58,
                        'ryukyoku': 0.58,
                        'riichi': 0.60,
                        'hora': 0.56,
                    }.get(target_key, 0.62)
                    if c_ratio < min_strip:
                        continue
                    # Require matching hue across the button body band so anime hair/clothing
                    # touching only the bottom trapezoid edge cannot false-trigger a call/riichi/hora.
                    body = rgb[
                        round(cy_s - 10 * sy) : round(cy_s + 30 * sy),
                        round(cx_s - 72 * sx) : round(cx_s + 72 * sx),
                    ].astype(np.int16)
                    if not body.size:
                        continue
                    body_mask = _action_hue_mask(body, target_key)
                    if body_mask is None or float(body_mask.mean()) < 0.35:
                        continue
                txt = rgb[top_s : round(cy_s + 36 * sy), round(cx_s - 102 * sx) : round(cx_s + 102 * sx)].astype(np.int16)
                if not txt.size:
                    continue
                tluma = 0.299 * txt[:, :, 0] + 0.587 * txt[:, :, 1] + 0.114 * txt[:, :, 2]
                dark_rim = ndimage.maximum_filter((txt.max(2) < 92) | (tluma < 78), size=max(3, round(12 * sy)))
                bright_ink = (txt.max(2) > 165) & (tluma > 125)
                ink_ratio = float((bright_ink & dark_rim).mean())
                if not (0.015 <= ink_ratio <= 0.48):
                    continue
                if target_key in ('riichi', 'hora'):
                    white_ink = float(((txt[:, :, 0] > 205) & (txt[:, :, 1] > 195) & (txt[:, :, 2] > 160) & dark_rim).mean())
                    if white_ink < 0.015:
                        continue
                sc_eff = min(0.92, max(threshold, 0.80 + 0.12 * c_ratio))
                hit_d = dict(
                    verification_status='verified',
                    intent=target_key,
                    visual_state=target_key,
                    glyph=f'{target_key}_i18n',
                    cv_method='row_slot_color_i18n',
                    cv_score=sc_eff,
                    raw_ncc=0.0,
                    color_fraction=c_ratio,
                    client_xy=(cx_s, cy_s),
                    target_bbox=(left_s, top_s, right_s, bot_s),
                )
                if target_key != 'pass':
                    hit_d['pass_anchor'] = (round(ax0), round(ay0))
                matched_slots.append(hit_d)
            return matched_slots[0] if len(matched_slots) == 1 else None

        # A colored slot can be animated scenery. Require glyph evidence.
        locate=band(w/2+192*sx,h/2+218*sy,w/2+615*sx,h/2+428*sy)
        anchor=locate('pass') or locate('pass_cn') or locate('skip_j') or _slot_color_fallback('pass', None)
        if not anchor:
            continue
        if 'reason' in anchor:
            return anchor
        ax,ay=anchor['client_xy']
        if abs(ax-w/2-400*sx)>85*sx or abs(ay-h/2-322*sy)>65*sy:
            return reject('cancel_outside_right_slot')
        right=band(ax+125*sx,ay-250*sy,ax+766*sx,ay+80*sy)
        if any(right(k) for k in _ROW_FEATURES if k not in ('reach_gold_cn','riichi_cn','ron_cn','tsumo_cn','pass_cn','pon_cn','hora_cn')):
            return reject('button_right_of_cancel')
        if key=='pass':
            return anchor
        if key=="ryukyoku":
            kr = _kyushu_row(rgb,anchor,sx,sy,threshold)
            if kr and kr.get("verification_status") == "verified":
                return kr
            fb_kr = _slot_color_fallback("ryukyoku", (ax, ay))
            if fb_kr is not None:
                fb_kr["cv_score"] = min(fb_kr["cv_score"], anchor["cv_score"])
                return fb_kr
            return kr
        names={'chi':['chi'],'pon':['pon','pon_cn','pon_j'],'kan':['kan','kan_cn'],'riichi':['riichi'],
               'hora':['ron','hora_cn','tsumo'],'north':['north']}.get(key,[])
        search=band(ax-1510*sx,ay-261*sy,ax+142*sx,ay+87*sy)
        hits=[m for name in names if (m:=search(name))]
        if not hits and key == 'riichi' and anchor.get('cv_method') == 'row_ncc':
            # Search the row, not the table. A gold label requires an independently
            # verified skip glyph and exactly one position aligned to its slots.
            l,t = max(0,round(ax-1150*sx)), max(0,round(ay-98*sy))
            r,b = round(ax-166*sx), min(h,round(ay+93*sy))
            if r>l and b>t:
                # Sample both phases of the downscaled text grid to avoid
                # losing narrow glyph strokes to subpixel rounding.
                for dy in (0, max(1,round(2*sy))):
                    if b+dy>h:
                        continue
                    crop=Image.fromarray(rgb[t+dy:b+dy,l:r]).resize((round((r-l)/(4*sx)),round((b-t)/(4*sy))))
                    red,green,blue=np.asarray(crop,dtype=np.float32).transpose(2,0,1)
                    ink=np.clip((green-90)*1.8,0,255)*(red>155)*(red-blue>52)
                    score,u,v,margin=_match_word(ink,"reach_gold_cn",return_margin=True)
                    if score==-2:
                        return reject("duplicate_label")
                    if score>=threshold and margin>.20:
                        px,py=round(l+u*(r-l)/crop.width),round(t+dy+v*(b-t)/crop.height)
                        if abs(py-ay)<30*sy and min(abs(ax-px-i*338*sx) for i in (1,2,3))<45*sx:
                            hits.append(dict(verification_status="verified",intent=key,visual_state=key,
                                glyph="reach_gold_cn",cv_method="row_gold_ncc",cv_score=score,
                                client_xy=(px,py),target_bbox=(round(px-106*sx),round(py-50*sy),
                                round(px+106*sx),round(py+50*sy))))
                            break
        if len(hits)>1:
            return reject('multiple_action_glyphs')
        if not hits:
            fb_hit = _slot_color_fallback(key, (ax, ay))
            if fb_hit is not None:
                fb_hit['cv_score'] = min(fb_hit['cv_score'], anchor['cv_score'])
                return fb_hit
            return reject('claim_missing_or_ambiguous')
        hit=hits[0]
        if 'reason' in hit:
            return hit
        x,y=hit['client_xy']
        if not ((abs(y-ay)<48*sy and x<ax-230*sx) or (110*sy<ay-y<205*sy and x<=ax+42*sx)):
            return reject('outside_action_rows')
        if key=='hora' and not _win_ok(intent,hit['glyph']):
            return reject('win_type_conflict')
        hit['pass_anchor']=(ax,ay)
        hit['cv_score']=min(hit['cv_score'],anchor['cv_score'])
        return hit
    return None

def verify_action_roi(rgb,intent,threshold,profile='gray'):
    if profile=="auto":
        native=_read_row(rgb,intent,threshold)
        if native is not None:
            if native.get("reason")!="claim_missing_or_ambiguous":
                return native
            # A known skip glyph can coexist with a localized action. Only
            # accept an independent full row reading at the same skip anchor.
            fallback=_font_action_roi(rgb,intent,threshold,"gray")
            if fallback.get("verification_status")=="verified" and fallback.get("profile")=="gray":
                ref=_read_row(rgb,"pass",threshold)
                pt=fallback.get("pass_anchor")
                if pt and ref and ref.get("client_xy") and max(abs(x-y) for x,y in zip(pt,ref["client_xy"]))<.04*rgb.shape[1]:
                    return fallback
            return native
        color=_font_action_roi(rgb,intent,threshold,"cyan")
        if color.get("verification_status")=="verified":
            return color
        return _font_action_roi(rgb,intent,threshold,"gray")
    if rgb.ndim==3 and rgb.shape[2]==3 and rgb.dtype==np.uint8 and profile=='gray':
        result=_read_row(rgb,intent,threshold)
        if result is not None:
            return result
    return _font_action_roi(rgb,intent,threshold,profile)

def verify_choice(rgb,kind,choice,slot):
    key=_intent(kind)
    no=dict(verification_status='rejected',reason='unconfirmed_choice_panel')
    if not choice or not choice.get('resolved') or key not in ('chi','pon','kan'):
        return no
    n,i=choice['candidate_count'],choice['candidate_index']
    if not (2<=n<=6 and 0<=i<n):
        return no
    h,w=rgb.shape[:2]
    s=min(h/720,w/1280)
    x0,y0=int(w/2-480*s),int(h/2+42*s)
    roi=rgb[y0:int(h/2+224*s),x0:int(w/2+480*s)]
    r,g,b=roi.transpose(2,0,1)
    lo=np.minimum(np.minimum(r,g),b)
    white=(lo>157)&((np.maximum(np.maximum(r,g),b)-lo)<57)
    labels,_=ndimage.label(ndimage.binary_closing(white,iterations=max(1,round(s*4))))
    groups=[]
    for ys,xs in ndimage.find_objects(labels):
        a,b=xs.stop-xs.start,ys.stop-ys.start
        if 28*s<b<109*s and 49*s<a<(228 if slot.startswith("candidates_kan") else 205)*s and white[ys,xs].mean()>.41:
            groups.append((xs.start+x0,ys.start+y0,xs.stop+x0,ys.stop+y0))
    step=187 if slot.startswith('candidates_kan') else 133
    if slot.startswith('candidates_kan') and any(g[2]-g[0]>195*s for g in groups):
        # Four full faces in the wide selector, measured at 1884x1026.
        step=240
        groups=[g for g in groups if 195*s<g[2]-g[0]<228*s and 60*s<g[3]-g[1]<92*s]
    # Ignore outside avatars and the countdown beyond the expected panel span.
    groups=[g for g in groups if abs((g[0]+g[2])/2-w/2)<((n-1)*step/2+40)*s]
    # A river or a pale player avatar above the selector may have tile-like
    # dimensions. Select one complete horizontal row, never truncate extra items.
    rows=set()
    for box in groups:
        cy=(box[1]+box[3])/2
        if not 95*s <= cy-h/2 <= 195*s:
            continue
        row=tuple(sorted(g for g in groups if abs((g[1]+g[3])/2-cy)<=15*s))
        if len(row)==n:
            rows.add(row)
    if len(rows)!=1:
        return dict(no,reason="choice_row_count",detected=len(groups),expected=n)
    groups=next(iter(rows))
    rect=np.array(groups)
    centers=(rect[:,:2]+rect[:,2:])//2
    if (np.ptp(centers[:,1])>10*s or abs(centers[:,0].mean()-w/2)>26*s
        or np.max(abs(np.diff(centers[:,0])-step*s))>26*s):
        return no
    score=min(float(white[t-y0:b-y0,l-x0:r-x0].mean()) for l,t,r,b in groups)
    if not np.isfinite(score) or score<.56:
        return no
    dims=rect[:,2:]-rect[:,:2]
    score=min(float((dims.min(0)/dims.max(0)).min()),float(1-np.max(abs(np.diff(centers[:,0])-step*s))/(step*s)))
    return dict(verification_status='verified',intent=key,visual_state=key,client_xy=tuple(map(int,centers[i])),
                target_bbox=tuple(map(int,rect[i])),cv_method='choice_panel',cv_score=score,
                candidate_index=i,candidate_count=n)


def five_variant(frame,x,y,width,suit):
    # Exclude red centre pip (pin/sou) and the red lower character (man).
    import numpy as np
    left,right=round(x-.42*width),round(x+.42*width)
    top,bottom=round(y-.61*width),round(y+(.61 if suit!='m' else -.04)*width)
    if left<0 or top<0 or right>frame.shape[1] or bottom>len(frame):
        return None
    patch=frame[top:bottom,left:right].astype(np.int16)
    if not patch.size:return None
    r,g,b=patch.transpose(2,0,1)
    region=np.ones(r.shape,bool)
    if suit!='m':
        region[round(.34*len(r)):round(.66*len(r))]=False
    red=((r-g>42)&(r-b>32)&(r>90)&region).sum()
    dark=((r<110)&(b-r>-12)&(g<140)&region).sum()
    if red+dark<region.sum()*.045:return None
    if red>2*dark:return True
    if dark>2*red:return False
    return None
