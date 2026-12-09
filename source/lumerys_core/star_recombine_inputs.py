"""Resolve additive or Screen stellar layers on the native pixel grid."""
from io import BytesIO
from pathlib import Path

import numpy as np

from .star_node import valid_pair
from .syqon import STUDIO, AXIOM_MODELS, valid_result


def external_signature(path):
    try:
        info = Path(path).stat()
    except OSError:
        return (path, None)
    return path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _blend(header):
    marker = str(header.get('SYQON_STAR_LAYER_FORMAT', '')).strip().upper()
    return 'screen' if marker == 'SCREEN' else 'additive'


def load_studio_stars(payload, reference):
    from astropy.io import fits
    with fits.open(BytesIO(payload), memmap=False) as source:
        hdu = next((h for h in source if h.is_image and h.shape), None)
        if hdu is None or _blend(hdu.header) != 'screen':
            raise ValueError('SyQon returned a stellar layer without a supported Screen format.')
        data=hdu.data
        if data.dtype.kind!='f' or not np.isfinite(data).all():
            raise ValueError('SyQon stars require finite floating-point FITS.')
        if str(hdu.header.get('ROWORDER','')).strip().upper()=='BOTTOM-UP':
            data=np.flip(data,axis=-2)
        if reference.ndim==3 and data.shape==(3,*reference.shape[:2]):
            data=np.moveaxis(data,0,-1)
        elif reference.ndim==2 and data.shape==(1,*reference.shape):
            data=data[0]
        if data.shape!=reference.shape:
            raise ValueError('SyQon stars do not match the stellar pixel grid.')
        stars=np.array(data,dtype=reference.dtype,order='C',copy=True)
        if not np.isfinite(stars).all():raise ValueError('SyQon stars exceed the input precision.')
        stars.setflags(write=False)
        return stars


def load_registered_rgb(path, shape, *, with_blend=False):
    from astropy.io import fits

    try:
        with fits.open(path, memmap=False) as source:
            hdu = next((hdu for hdu in source if hdu.is_image and hdu.shape), None)
            if hdu is None or hdu.shape != (3, *shape[:2]):
                raise ValueError('Select a registered RGB FITS with shape 3 × height × width.')
            data = hdu.data
            if data.dtype.kind != 'f':
                # Integer FITS has no implicit display normalization.
                raise ValueError('Export the registered RGB stars as floating-point FITS.')
            for row in range(0, data.shape[1], 128):
                if not np.isfinite(data[:, row:row + 128]).all():
                    raise ValueError('Stellar FITS contains non-finite pixels.')
            blend = _blend(hdu.header)
            if blend == 'screen' and str(hdu.header.get('ROWORDER','')).strip().upper() == 'BOTTOM-UP':
                data = np.flip(data,axis=-2)
            stars = np.moveaxis(data, 0, -1)
            stars.setflags(write=False)
            return (stars, blend) if with_blend else stars
    except OSError as exc:
        raise ValueError('Cannot read the registered stellar FITS.') from exc


def internal_layer(pipeline, state, ghs, integrated, upstream, shape, offset):
    missing_studio = False
    for index in range(len(upstream) - 1, -1, -1):
        node = upstream[index]
        if node['bypass']:
            continue
        if node['kind'] == 'separate_stars':
            pair = valid_pair(pipeline, state, ghs, integrated, upstream[:index], node)
            if pair is None:
                break
            stars, source_offset, domain, token = pair.images[1], pair.offset, pair.state, pair.token
            blend, label = 'additive', 'Separate Stars'
        elif node['kind'] == 'syqon' and node['settings'].model in (STUDIO,*AXIOM_MODELS):
            result = valid_result(pipeline, state, ghs, integrated, upstream[:index], node)
            if result is None or not result.stars_fits:
                missing_studio = True
                continue
            stars, source_offset, domain, token = result.stellar_pixels, result.offset, result.state, result.token
            blend, label = 'screen', ('SyQon Studio' if node['settings'].model == STUDIO else 'SyQon Axiom')
        else:
            continue
        x, y = (a - b for a, b in zip(offset, source_offset))
        height, width = shape[:2]
        if x < 0 or y < 0 or x + width > stars.shape[1] or y + height > stars.shape[0]:
            raise ValueError('The internal stellar layer does not cover the current crop.')
        return stars[y:y + height, x:x + width], domain == 'linear', (token, offset, shape[:2]), blend, label
    if missing_studio:
        raise ValueError('SyQon did not return a stellar layer. In Studio, enable Axiom’s Save star mask and click Done; for a single Axiom model, click Run.')
    raise ValueError('Run an upstream Separate Stars or SyQon Studio with an Axiom star mask, or select a registered RGB FITS.')
