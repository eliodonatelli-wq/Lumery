"""Native plane production and adjacency rules for multichannel stretch."""
from dataclasses import dataclass, replace
from typing import NamedTuple

import numpy as np

from . import hybrid_stretch as hybrid
from .palette_native import NativePaletteSettings, acquire

VERSION = '0.1.0'
EXPORT_KINDS = ('palette', 'palette_native', 'multichannel_stretch')


@dataclass(frozen=True)
class Settings:
    source: str = 'rgb_estimate'
    ha_path: str = ''
    oiii_path: str = ''
    sii_path: str = ''
    channel_snapshots: tuple = ()
    alignment_confirmed: bool = False
    parameters: tuple = (None, None, None)

    synthesize_missing_sii: bool = False
    luminance_contrast: float = 0.0

    def __post_init__(self):
        if type(self.luminance_contrast) not in (int, float) or not 0 <= self.luminance_contrast <= 1:
            raise ValueError("Final luminance contrast must be between 0 and 1")
        if not isinstance(self.synthesize_missing_sii, bool):
            raise ValueError("Expected a boolean for SII synthesis")
        if not isinstance(self.parameters, (tuple, list)) or len(self.parameters) != 3:
            raise ValueError('Three multichannel parameter slots required')
        params = tuple(hybrid.Parameters(**p) if isinstance(p, dict) else p for p in self.parameters)
        for p in params:
            if p is not None and (not isinstance(p, hybrid.Parameters)
                    or not np.isfinite((p.weak, p.bright, p.center, p.width, p.protection)).all()
                    or not (0 <= p.weak <= 14 and 0 <= p.bright <= 14 and 0 <= p.center <= 1
                            and 0 <= p.width <= 1 and 0 <= p.protection <= 50)):
                raise ValueError('Invalid multichannel stretch parameters')
        object.__setattr__(self, 'parameters', params)
        native = self.native()
        object.__setattr__(self, 'channel_snapshots', native.channel_snapshots)

    def native(self):
        native = NativePaletteSettings(source=self.source, ha_path=self.ha_path,
                                     oiii_path=self.oiii_path, sii_path=self.sii_path,
                                     channel_snapshots=self.channel_snapshots,
                                     alignment_confirmed=self.alignment_confirmed)
        if self.synthesize_missing_sii and not native.has_sii():
            return replace(native, synthetic=True)
        return native

    def source_key(self):
        return (self.source, self.ha_path, self.oiii_path, self.sii_path,
                self.channel_snapshots, self.alignment_confirmed, self.synthesize_missing_sii)


class GasBundle(NamedTuple):
    producer: str
    planes: tuple
    origin: str
    geometry: tuple
    offset: tuple
    state: str
    sii_origin: str


def predecessor(modules, index):
    """Bypassed nodes are transparent; every active nonproducer is a boundary."""
    for module in reversed(modules[:index]):
        if not module['bypass']:
            return module['id'] if module['kind'] == 'multichannel_stretch' else None
    return None


def gas_names(bundle):
    names = ('Ha_estimate', 'OIII_estimate', 'SII_estimate') if bundle.origin == 'rgb_estimate' else ('Ha', 'OIII', 'SII')
    if bundle.sii_origin == "synthetic":
        names = (*names[:2], "SII_Synthetic")
    return tuple(name + '_stretched' for name in names[:len(bundle.planes)])


def apply_luminance_contrast(rgb, anchor, strength):
    """Modify only the newly composed RGB, lifting signal above the stretched sky."""
    if strength == 0 or anchor is None:
        return
    for start in range(0, len(rgb), 256):
        block = rgb[start:start + 256]
        luminance = block @ (0.2126, 0.7152, 0.0722)
        peak = block.max(axis=-1)
        active = (luminance > anchor) & (peak < 1) & (block.min(axis=-1) >= 0)
        y = luminance[active]
        # The requested relative gain fades smoothly into the available headroom.
        requested = 4 * strength * (y - anchor) / y
        room = 1 - peak[active]
        gain = 1 + requested * room / (room + requested * peak[active])
        block[active] *= gain[:, None]


def render(image, settings, load, cache, producer, offset, state, cancel):
    from .model import Cancelled

    def check():
        if cancel.is_set():
            raise Cancelled()

    check()
    if settings.source == 'rgb_estimate' and state != 'linear':
        raise ValueError('Multichannel Stretch requires linear RGB. Remove the upstream stretch or select registered linear mono gases.')
    if 'raw' in cache and cache['raw'].shape[:2] != image.shape[:2]:
        cache.clear()
    native = settings.native()
    if 'raw' not in cache:
        raw = acquire(image, native, load(), cancel)
        raw.setflags(write=False)
        cache['raw'] = raw
    raw = cache['raw']
    count = 3 if native.has_sii() else 2
    if 'analysis' not in cache:
        analysis = hybrid.analyze(tuple(raw[..., i] for i in range(count)))
        check()
        cache['analysis'] = analysis
    analysis = cache['analysis']
    records = cache.get('planes', ())
    new = []
    for i, (pedestal, suggestion) in enumerate(zip(analysis.offsets, analysis.suggestions)):
        check()
        params = settings.parameters[i] or suggestion or hybrid.INITIAL
        if (i < len(records) and records[i][0] == params
                and (not records[i][3] or settings.parameters[i] is None)):
            new.append(records[i])
            continue
        fallback = False
        try:
            curve = hybrid.build_curve(analysis, params)
        except ValueError as exc:
            if settings.parameters[i] is not None or analysis.sky is None:
                raise ValueError(f'{hybrid.GASES[i]}: {exc}. Settings kept. {analysis.message}') from exc
            curve = hybrid.sky_safe_reference(analysis)
            fallback = True
        plane = np.empty(raw.shape[:2], dtype=np.float64)
        for start in range(0, len(plane), 256):
            check()
            plane[start:start+256] = curve(raw[start:start+256, :, i] + pedestal)
        plane.setflags(write=False)
        new.append((params, plane, curve(np.linspace(0, 1, 320)), fallback))
    check()
    cache['planes'] = tuple(new)
    planes = tuple(record[1] for record in new)
    sii_origin = 'synthetic' if native.synthetic else 'supplied' if count == 3 else 'absent'
    bundle = GasBundle(producer, planes, settings.source, raw.shape[:2], offset, 'nonlinear', sii_origin)
    message = analysis.message
    fallback_gases = [gas for gas, record in zip(hybrid.GASES, new) if record[3]]
    if fallback_gases:
        message += '\n' + ', '.join(fallback_gases) + ': using the conservative reference stretch to preserve the measured sky; no Auto transition applied.'
    if settings.source == 'rgb_estimate':
        message += '\nEstimated RGB gases. Stellar peaks may bias OIII P97.'
    diagnostic = dict(sii_origin=sii_origin, message=message, sky=analysis.sky, sigma=analysis.sigma, anchored=analysis.sky is not None,
                      suggestions=analysis.suggestions, parameters=tuple(record[0] for record in new),
                      curves=tuple(record[2] for record in new))
    rgb = hybrid.compose(planes)
    if settings.luminance_contrast:
        if analysis.sky is None:
            diagnostic['message'] += '\nFinal luminance contrast inactive: no reliable sky anchor.'
        else:
            apply_luminance_contrast(rgb, hybrid.reference(analysis.sky), settings.luminance_contrast)
    return rgb, bundle, diagnostic
