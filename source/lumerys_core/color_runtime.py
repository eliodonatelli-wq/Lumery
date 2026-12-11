"""Range adapter for the vendored Nebula Colors engine.

The mixer expects RGB in [0, 1], while upstream curves can legitimately produce
signed or over-range linear RGB. A shared affine working range lets the mixer
run without per-channel clipping; the inverse mapping restores the input scale.
"""
import numpy as np
from .vendor.nebula import mixer


def _identity(values):
    return (all(float(v) == 0. for v in values['tone'].values())
            and all(float(v) == 0. for v in values['primary'].values())
            and all(float(v) == 0. for group in values['color'].values()
                    for v in group.values()))


def native_range(source):
    low, high = float(np.min(source)), float(np.max(source))
    if low >= 0. and high <= 1.:
        return (0., 1.)
    span = high - low
    pad = max(span * .02, np.finfo(np.float32).eps * max(abs(low), abs(high), 1.))
    return (low-pad, span+2*pad)


def pick_reference(payload, modules, key, working_range=None):
    index = next(i for i,m in enumerate(modules) if m['id'] == key)
    module = modules[index]
    input_key = 'input' if not index else modules[index-1]['id']
    ingress = payload['base'] if not index else payload['stages'].get(input_key)
    if ingress is None or ingress.ndim != 3 or ingress.shape[-1] != 3:
        raise ValueError('No RGB input for this Colors node.')
    if working_range is None:
        working_range = payload.get('diagnostics',{}).get(key,{}).get('color_range')
    raw = process(ingress, module['settings'].values(), working_range=working_range, picker=True)
    state = payload['states'].get(input_key, payload['output_state'])
    shape = payload.get('geometries',{}).get(input_key, ingress.shape)
    offset = payload.get('offsets',{}).get(input_key, (0,0))
    return raw, state, shape, offset


def process(image, values, cache=None, working_range=None, picker=False, check=None):
    """Apply Colors on normalized working RGB and restore signed input range."""
    ch = values.get('chromatic')
    replacement = ch and ch['source'] is not None and ch['intensity'] != 0
    white_balance = ch and (ch['temperature'] or ch['tint'])
    modified = ch and ch['reference'] == 'modified'
    if _identity(values) and not (replacement or white_balance or picker):
        return image
    cache = {} if cache is None else cache
    source = np.asarray(image)
    if (ch and not picker and source.ndim == 3 and source.shape[-1] == 3
            and source.dtype.kind == 'f' and source.shape[0]*source.shape[1] > 4_000_000):
        if not np.isfinite(source).all():
            raise ValueError('Nebula Colors requires finite numeric RGB data.')
        ref = working_range or native_range(source)
        dtype = np.float32 if ref == (0., 1.) else source.dtype
        out = np.empty(source.shape,dtype=dtype)
        stride = max(1,1_000_000//source.shape[1])
        for top in range(0,source.shape[0],stride):
            if check is not None:check()
            chunk=slice(top,top+stride)
            out[chunk]=process(source[chunk],values,working_range=ref)
        return out
    key = (id(image), source.shape, source.dtype.str, working_range)
    if cache.get('source_key') != key:
        # Keep the legacy path bit-for-bit for the usual normalized input.
        if working_range is not None:
            offset, scale = working_range
            working = np.clip((source.astype(np.float32) - offset) / scale, 0., 1.)
        elif (source.ndim == 3 and source.shape[-1] == 3 and source.size
                and np.isfinite(source).all()
                and float(np.min(source)) >= 0. and float(np.max(source)) <= 1.):
            working = mixer._as_float01(source)
            offset, scale = 0., 1.
        else:
            # The host and Curves allow finite signed / HDR values. Map all
            # channels with one shared scale and offset, leaving headroom at
            # both ends so the mixer does not clip the source extrema.
            if source.ndim != 3 or source.shape[-1] != 3 or not source.size:
                raise ValueError('Nebula Colors requires a non-empty RGB image.')
            if source.dtype.kind not in 'uif' or not np.isfinite(source).all():
                raise ValueError('Nebula Colors requires finite numeric RGB data.')
            data = source.astype(np.float64, copy=False)
            offset, scale = native_range(data)
            working = ((data - offset) / scale).astype(np.float32)
            # Keep roundoff inside the working interval; original pixels are
            # at least 2% of the range from either bound.
            working = np.clip(working, 0., 1.)
        cache.clear()
        cache.update(source_key=key, source=image, input=working,
                     offset=offset, scale=scale)
    working = cache['input']
    if picker:
        return reference_preview(working, values)
    adjust_ranges = selective_active(values)
    original_masks = {}
    if adjust_ranges and not modified:
        original_masks = cache.get('masks')
        if original_masks is None:
            original_masks = mixer._compute_masks(working)
            if sum(v.nbytes for v in original_masks.values()) <= 96 * 1024**2:
                cache['masks'] = original_masks
    active_color = adjust_ranges or any(values['color'].get('white_black', {}).values())
    if active_color and not adjust_ranges:
        # The vendored mixer visits every key, even when only Global is active.
        original_masks = dict.fromkeys(mixer.COLOR_RANGES, 0.)
    if any(values['tone'].get(k,0) for k in ('exposure','highlights','shadows','whites','blacks')):
        toned = mixer._apply_tone(working, values['tone'])
    else:
        toned = working
    if white_balance:
        toned = balance_white(toned, ch)
    if replacement:
        tkey = (tuple(values['tone'].items()), ch['temperature'],
                ch['tint'], ch['reference'])
        toned = replace_color(toned, toned if modified else working, ch, cache, tkey)
    if active_color:
        masks = mixer._compute_masks(toned) if modified and adjust_ranges else original_masks
        toned = mixer._apply_color_mixer(toned, masks, values['color'])
    mapped = mixer._apply_primaries(toned, values['primary']) if any(values['primary'].values()) else toned
    if cache['offset'] == 0. and cache['scale'] == 1.:
        return mapped
    dtype = source.dtype if source.dtype.kind == 'f' else np.dtype(np.float32)
    return (mapped.astype(np.float64) * cache['scale'] + cache['offset']).astype(dtype)


def balance_white(rgb, settings):
    temperature = settings['temperature'] / 100
    tint = settings['tint'] / 100
    if not (temperature or tint):
        return rgb
    gain = np.exp(np.array([.26 * temperature + .14 * tint,
                            -.24 * tint,
                            -.31 * temperature + .14 * tint], dtype=np.float32))
    adjusted = rgb * gain
    luminance = mixer._luminance(rgb)
    changed = mixer._luminance(adjusted)
    adjusted *= np.divide(luminance, changed, out=np.ones_like(changed),
                          where=changed > 0)[..., None]
    return preserve_luminance(adjusted, luminance)


def preserve_luminance(rgb, luminance):
    """Project toward neutral only as far as the working gamut requires."""
    chroma = rgb - mixer._luminance(rgb)[..., None]
    pos = chroma.max(axis=-1)
    neg = -chroma.min(axis=-1)
    head = np.minimum(
        np.divide(1-luminance, pos, out=np.ones_like(pos), where=pos > 0),
        np.divide(luminance, neg, out=np.ones_like(neg), where=neg > 0))
    return np.clip(luminance[..., None] + chroma * np.minimum(head, 1)[..., None], 0, 1)


def replace_color(rgb, reference, settings, cache=None, ref_key=None):
    if settings['source'] is None or settings['intensity'] == 0:
        return rgb
    cache = {} if cache is None else cache
    src = np.asarray(settings['source'], dtype=np.float32)[None, :]
    dst = np.asarray(settings['target'], dtype=np.float32)[None, :]
    sh, ss, _ = mixer._rgb_to_hsv(src)
    th, ts, _ = mixer._rgb_to_hsv(dst)
    if ss[0] < .01:
        return rgb
    hue_shift = 0 if ts[0] < 1e-6 else (th[0] - sh[0] + .5) % 1 - .5
    k = (ref_key, tuple(settings['source']), tuple(settings['target']),
         settings['left'], settings['right'])
    if cache.get('replace_key') == k:
        weight, destination = cache['replacement']
    else:
        rh, rs, _ = mixer._rgb_to_hsv(reference)
        delta = (rh * 360 - sh[0] * 360 + 180) % 360 - 180
        width = np.where(delta < 0, settings['left'], settings['right'])
        weight = mixer._smoothstep((1 - np.abs(delta) / width) * 2)
        weight *= mixer._smoothstep(rs / .12)
        h, sat, value = mixer._rgb_to_hsv(rgb)
        # Keep other shades relative to the source rather than painting a flat swatch.
        target_sat = (sat * (ts[0] / ss[0]) if ts[0] <= ss[0] else
                      1 - (1 - sat) * ((1 - ts[0]) / max(1e-6, 1 - ss[0])))
        destination = preserve_luminance(
            mixer._hsv_to_rgb((h + hue_shift) % 1, np.clip(target_sat, 0, 1), value),
            mixer._luminance(rgb))
        if (weight.nbytes + destination.nbytes) <= 64 * 1024**2:
            cache.update(replace_key=k, replacement=(weight, destination))
    return rgb + (weight * (settings['intensity'] / 100))[..., None] * (destination - rgb)


def selective_active(values):
    return any(any(values['color'].get(key, {}).values()) for key in mixer.COLOR_RANGES)


def reference_preview(working, values):
    ch = values.get('chromatic', {})
    return (balance_white(mixer._apply_tone(working, values['tone']), ch)
            if ch.get('reference') == 'modified' else working)
