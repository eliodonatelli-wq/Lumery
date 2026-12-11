"""Experimental, additive wavelet detail controls. No structure or star detection."""
from dataclasses import dataclass
from math import floor, log2

import numpy as np
from scipy.ndimage import convolve1d

VERSION = '0.2.0-wavelet'
COMPATIBLE_VERSIONS = (VERSION, '0.1.0-wavelet')
WEIGHTS = (.58, .77, .44)


@dataclass(frozen=True)
class WaveletSettings:
    fine: int = 0
    fine_scale: int = 0
    medium: int = 0
    medium_scale: int = 0
    large: int = 0
    large_scale: int = 0
    mix: int = 100

    def __post_init__(self):
        if any(type(x) is not int or not 0 <= x <= 100 for x in (self.fine, self.medium, self.large, self.mix)):
            raise ValueError('Wavelet intensity must be 0–100.')
        if any(type(x) is not int or not -40 <= x <= 40 for x in (self.fine_scale, self.medium_scale, self.large_scale)):
            raise ValueError('Wavelet scale offset must be −40 to +40.')


def weights(settings, divisor=1):
    """Shift each three-band profile smoothly; preview scale stays in source pixels."""
    combined = {}
    for start, amount, offset in ((1, settings.fine, settings.fine_scale),
                                  (2, settings.medium, settings.medium_scale),
                                  (3, settings.large, settings.large_scale)):
        if not amount:
            continue
        shift = start + offset / 100 - log2(divisor)
        for j, peak in enumerate(WEIGHTS):
            i = floor(shift) + j
            fraction = shift - floor(shift)
            for k, f in ((i, 1-fraction), (i+1, fraction)):
                if k >= 0 and f > 1e-10:
                    combined[k] = combined.get(k, 0.) + peak * f * amount / 100
    return combined


def _smooth(a, step):
    k = np.zeros(4*step+1, dtype=a.dtype)
    k[::step] = np.asarray([1, 4, 6, 4, 1], dtype=a.dtype) / 16
    try:
        import cv2
    except ImportError:
        return convolve1d(convolve1d(a, k, axis=1, mode='mirror'), k, axis=0, mode='mirror')
    return cv2.sepFilter2D(a, -1, k, k, borderType=cv2.BORDER_REFLECT_101)


def _filtered_band(band, floor_value):
    sample = band[::4, ::4]
    med = np.median(sample)
    noise = max(float(np.median(np.abs(sample-med)))*1.4826*2.6, floor_value)
    confidence = band*band
    confidence /= confidence + noise**2
    band *= confidence
    return band


def apply(image, settings, divisor=1, bank=None, *, cache_limit=0, check=None):
    """Return all selected bands summed on the same input; optional bounded cache."""
    coeffs = weights(settings, divisor)
    if not coeffs or settings.mix == 0:
        return image, {} if bank is None else bank
    if check is None:
        check = lambda: None
    dtype = np.float64 if image.dtype == np.float64 else np.float32
    is_rgb = image.ndim == 3
    if is_rgb:
        light = (image[..., 0]*.2126 + image[..., 1]*.7152 + image[..., 2]*.0722).astype(dtype, copy=False)
    else:
        light = image.astype(dtype, copy=False)
    limit = max(1e-12, float(np.max(np.abs(light)))*1e-6)
    cached = {} if bank is None else dict(bank)
    available = int(cache_limit)//light.nbytes
    field = np.zeros_like(light)
    missing = set(coeffs)-cached.keys()
    for i, g in coeffs.items():
        if i in cached:
            check()
            field += cached[i]*g
    if missing:
        blurred = light
        for i in range(max(missing)+1):
            check()
            coarse = _smooth(blurred, 2**i)
            if i in missing:
                b = _filtered_band(blurred - coarse, limit)
                field += b*coeffs[i]
                if available:
                    while len(cached) >= available:
                        cached.pop(next(iter(cached)))
                    cached[i] = b
            blurred = coarse
    check()
    # Protect the numeric range, not a luminance region. The signed change
    # boldly raises bright crests and lowers dark ones; no dark-region mask.
    def mix_result(result):
        if settings.mix != 100:
            # Mix after the filter's range guard; it is an actual blend with input.
            result -= image
            result *= settings.mix / 100
            result += image
        return result, cached
    if not is_rgb:
        low = np.minimum(image, 0)
        high = np.maximum(image, 1)
        return mix_result(np.clip(image+field,low,high).astype(image.dtype,copy=False))
    positive_light = light > limit
    ratio = np.divide(field, light, out=np.zeros_like(field), where=positive_light)
    peak = np.maximum(np.maximum(image[...,0], image[...,1]), image[...,2])
    upper = np.divide(1., peak, out=np.full_like(light,np.inf), where=peak>limit)
    gain = np.clip(1+ratio,0,np.maximum(upper,1))
    return mix_result((image*gain[...,None]).astype(image.dtype,copy=False))
