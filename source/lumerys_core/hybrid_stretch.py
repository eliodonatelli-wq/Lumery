"""Numerical core of the isolated hybrid stretch experiment."""
from dataclasses import dataclass

import numpy as np
from scipy.integrate import cumulative_trapezoid
from scipy.interpolate import CubicHermiteSpline, PchipInterpolator
from scipy.ndimage import convolve
from scipy.optimize import least_squares

from .vendor.ghs import core as ghs


GASES = ('Hα', 'OIII', 'SII')
EXTRACTION = np.array(((1., 0., 0.), (0., .5, .5)))
NEIGHBORS = np.ones((3, 3), dtype=np.uint8)
NEIGHBORS[1, 1] = 0
QUADRATURE = np.polynomial.legendre.leggauss(4)
SCALE = np.arcsinh(80.)


@dataclass(frozen=True)
class Parameters:
    weak: float = 6.
    bright: float = 2.4
    center: float = .053
    width: float = .014
    protection: float = 2.5


INITIAL = Parameters()


@dataclass(frozen=True)
class Analysis:
    sky: float | None
    offsets: tuple
    sigma: float
    suggestions: tuple
    message: str


def reference(x):
    return np.arcsinh(80 * x) / SCALE


def reference_slope(x):
    return 80 / (SCALE * np.hypot(1, 80 * x))


def extract(rgb):
    rgb = np.asarray(rgb)
    if rgb.ndim != 3 or rgb.shape[-1] != 3 or not np.isfinite(rgb).all():
        raise ValueError('Select a finite linear RGB image for dual-band extraction.')
    return tuple(np.moveaxis(rgb.astype(np.float64) @ EXTRACTION.T, -1, 0))


def mad(a, axis):
    return 1.4826 * np.median(np.abs(a - np.median(a, axis=axis, keepdims=True)), axis=axis)


def suggest(image, b, sigma, local_sky_noise):
    h, w = image.shape
    blocks = image[:h // 8 * 8, :w // 8 * 8].reshape(h // 8, 8, w // 8, 8)
    blocks = blocks.transpose(0, 2, 1, 3)
    level = np.median(blocks, axis=(2, 3))
    bright = level > b + 3 * sigma
    keep = bright & (convolve(bright.astype(np.uint8), NEIGHBORS, mode='constant') >= 2)
    if np.count_nonzero(keep) < 34:
        return None, int(keep.sum())
    selected = blocks[keep]
    dx = np.diff(selected, axis=2).reshape(len(selected), -1)
    dy = np.diff(selected, axis=1).reshape(len(selected), -1)
    local = np.maximum(mad(dx, 1), mad(dy, 1)) / np.sqrt(2)
    ratio = float(np.median((level[keep] - b) / np.maximum(local, local_sky_noise)))
    weak = 2.4 + 3.6 * ratio / (ratio + 3)
    p85, p97 = np.percentile(level[keep], (85, 97))
    start = max(b + 2.5 * sigma, float(p85))
    end = max(start + 2 * sigma, float(p97))
    return Parameters(weak, 2.4, (start + end) / 2, end - start, 2.5), int(keep.sum())


def ordinary(n, reason):
    return Analysis(None, (0.,) * n, 0., (INITIAL,) * n,
                    f'Auto uncertain: {reason}. Using ordinary GHS (Bright GHS).')


def analyze(images):
    n = len(images)
    h, w = images[0].shape
    grid = [(x, y, (i + j) % 2 == 0)
            for i, y in enumerate(range(160, h - 140, 144))
            for j, x in enumerate(range(140, w - 120, 144))]
    if len(grid) < 12:
        return ordinary(n, 'too few independent 128 × 128 sky tiles')
    xy = np.array([(x, y) for x, y, _ in grid])
    fit = np.array([flag for _, _, flag in grid])
    design = np.column_stack([np.ones(len(xy)), (xy - [w / 2, h / 2]) / 1000])
    tiles = np.stack([np.stack([im[y-64:y+64, x-64:x+64] for im in images])
                      for x, y in xy])
    levels = np.median(tiles, axis=(2, 3))
    noise = mad(tiles.reshape(len(xy), n, -1), -1)
    usable = np.all(noise > 0, axis=1)
    scales = np.median(noise[fit], axis=0)
    if np.any(scales <= 0):
        return ordinary(n, 'missing measurable sky dispersion')

    def block_span(side):
        count = 128 // side
        cells = np.median(tiles.reshape(len(xy), n, count, side, count, side), axis=(3, 5))
        low, high = np.percentile(cells.reshape(len(xy), n, -1), (10, 90), axis=-1)
        return (high - low) / np.maximum(noise, np.finfo(float).tiny)

    columns = []
    for index in range(n):
        seed = np.linalg.lstsq(design[fit], levels[fit, index], rcond=None)[0]
        model = least_squares(lambda c: (design[fit] @ c - levels[fit, index]) / scales[index],
                              seed, loss='soft_l1', f_scale=.35)
        columns.append(design @ model.x)
    residual = (levels - np.column_stack(columns)) / scales
    good = (usable & np.all(block_span(32) < .72, axis=1)
            & np.all(block_span(16) < 1.10, axis=1) & np.all(abs(residual) < .70, axis=1))
    train, check = good & fit, good & ~fit
    if train.sum() < 3 or check.sum() < 3:
        return ordinary(n, f'only {train.sum()} reference and {check.sum()} validation tiles')
    backgrounds = np.median(levels[train], axis=0)
    sky = float(np.median(backgrounds))
    local = np.median(noise[check], axis=0)
    sigma = float(max(local))
    offsets = sky - backgrounds
    if not 0 < sky < 1 or reference(sky - 2.5 * sigma) <= 0 or reference(sky + 2.5 * sigma) >= 1:
        return ordinary(n, 'the sky anchor lacks headroom in the experimental range')
    suggestions, warnings = [], []
    for gas, image, offset, dispersion in zip(GASES, images, offsets, local):
        params, count = suggest(image + offset, sky, sigma, dispersion)
        if params is not None:
            try:
                build_curve(Analysis(sky, (), sigma, (), ''), params)
            except ValueError:
                params = None
        if params is None:
            warnings.append(f'{gas}: no usable Auto transition ({count} coherent blocks); adjust manually')
        if params is not None and abs(params.width - 2 * sigma) < 1e-14:
            warnings.append(f'{gas}: Auto transition is at its minimum width')
        suggestions.append(params)
    span = np.ptp(levels[check] + offsets, axis=1)
    if np.max(span) > 3 * sigma:
        warnings.append('local sky differences remain')
    centers = xy[good]
    if np.ptp(centers[:, 0]) < w / 3 or np.ptp(centers[:, 1]) < h / 3:
        warnings.append('sky tiles are concentrated in part of the field')
    message = (f'Sky {sky:.6g} · σ {sigma:.4g} · {train.sum()} reference / {check.sum()} validation tiles'
               f' · typical residual {np.median(span):.3g}')
    if warnings:
        message += '\nAuto uncertain: ' + '; '.join(warnings) + '.'
    return Analysis(sky, tuple(offsets), sigma, tuple(suggestions), message)


def tails(y, low=.08, high=.82):
    y = np.asarray(y, dtype=np.float64)
    out = y.copy()
    below, above = y < low, y > high
    out[below] = low * np.exp((y[below] - low) / low)
    out[above] = high - (1 - high) * np.expm1(-(y[above] - high) / (1 - high))
    return out


class Transform:
    def __init__(self, curve, low=.08, high=.82):
        self.curve, self.low, self.high = curve, low, high

    def __call__(self, data):
        data = np.asarray(data, dtype=np.float64)
        curve = self.curve
        # The analytic domain is [0,1]. Preserve ordering outside it with tangent tails.
        y = curve(np.clip(data, 0, 1))
        slope = curve.derivative()
        y += np.minimum(data, 0) * slope(0) + np.maximum(data - 1, 0) * slope(1)
        if not np.isfinite(y).all():
            raise ValueError('The source range exceeds the numerical range of the curve.')
        return tails(y, self.low, self.high)


def sky_safe_reference(analysis):
    """Use the common reference curve without a gas transition."""
    b = analysis.sky
    width = analysis.sigma * INITIAL.protection
    x = np.unique(np.r_[np.linspace(0, 1, 8193), b - width, b, b + width])
    return Transform(PchipInterpolator(x, reference(x)),
                     min(.08, reference(b - width)), max(.82, reference(b + width)))


def transition_valid(sky, sigma, p):
    start = p.center - p.width / 2
    end = p.center + p.width / 2
    return sky + sigma * p.protection - 1e-14 <= start < end <= 1


def build_curve(analysis, p):
    if analysis.sky is None:
        x = np.linspace(0, 1, 8193)
        return Transform(PchipInterpolator(x, ghs.analytic(x, ghs.Settings(strength=p.bright, black=0))))
    b = analysis.sky
    width = analysis.sigma * p.protection
    start, end = p.center - p.width / 2, p.center + p.width / 2
    if width <= 0 or not 0 < b - width < b + width < 1:
        raise ValueError('the protected sky interval must be strictly inside (0, 1)')
    if not transition_valid(b, analysis.sigma, p):
        raise ValueError('the transition must start above the sky protection and end at or below 1')
    x = np.unique(np.r_[np.linspace(0, 1, 32769), b + np.linspace(-.012, .012, 8193), b])
    x = x[(x >= 0) & (x <= 1)]
    anchor = np.searchsorted(x, b)
    weight = -np.expm1(-((x - b) / width)**4)
    derivatives = []
    values = []
    for strength in (p.weak, p.bright):
        settings = ghs.Settings(strength=strength, symmetry=b, highlights=.5, background=0)
        base = PchipInterpolator(x, ghs.analytic(x, settings))
        slope = (1 - weight) * reference_slope(x) + weight * base.derivative()(x)
        y = cumulative_trapezoid(slope, x, initial=0)
        y += reference(b) - y[anchor]
        y[anchor] = reference(b)
        interpolator = PchipInterpolator(x, y)
        derivatives.append(interpolator.derivative())
        values.append(interpolator)
    weak, bright = derivatives

    def mix(t):
        u = np.clip((t - start) / p.width, 0, 1)
        return u*u*(3 - 2*u)

    knots = np.unique(np.r_[x, start, end])
    left, right = knots[:-1], knots[1:]
    delta = right - left
    nodes, weights = QUADRATURE
    t = (left[:, None] + right[:, None]) / 2 + delta[:, None] * nodes / 2
    correction = mix(t) * (bright(t) - weak(t))
    y = values[0](knots) + np.r_[0, np.cumsum(delta / 2 * (correction @ weights))]
    slope = weak(knots) + mix(knots) * (bright(knots) - weak(knots))
    curve = CubicHermiteSpline(knots, y, slope)
    critical = curve.derivative(2).roots(extrapolate=False)
    critical = critical[np.isfinite(critical)]
    if not np.isfinite(y).all() or np.min(curve.derivative()(np.r_[knots, critical])) <= 0:
        raise ValueError('the settings do not produce a strictly increasing curve')
    lo, hi = curve([b - width, b + width])
    if not 0 < lo <= hi < 1:
        raise ValueError('the protected sky interval cannot be preserved by bounded tails')
    return Transform(curve, min(.08, lo), max(.82, hi))


def compose(images):
    h, o = images[:2]
    return np.stack((h, o, o) if len(images) == 2 else (images[2], h, o), axis=-1)
