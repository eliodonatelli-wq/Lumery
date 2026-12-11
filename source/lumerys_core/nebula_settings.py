"""Validated serializable settings for the two independent Nebula stages."""
from dataclasses import dataclass
import json
from .vendor.nebula import palette
from .foraxx import extend_catalog,normalize_palette_names
from .sky_background import validate as validate_sky
from .gas_curves import validate as validate_gas
from . import spectral_extraction as spectral
from . import response_profiles as profiles
extend_catalog(palette)

def canonical(values):return json.dumps(values,sort_keys=True,separators=(',',':'),allow_nan=False)

def default_palette():
    name=next(iter(palette.DEFAULT_PRESETS));return canonical(palette._validate_presets({'state':palette.DEFAULT_PRESETS[name]})['state'])
@dataclass(frozen=True)
class PaletteSettings:
    data:str=default_palette()
    def __post_init__(self):
        if not isinstance(self.data,str):raise ValueError('Invalid Palette parameters')
        incoming=normalize_palette_names(json.loads(self.data))
        method=incoming.pop('extraction_method','matrix')
        confirmed=incoming.pop('extraction_setup_confirmed',False)
        response=profiles.validate_snapshot(incoming.pop('response_profile',''))
        spectral.validate_method(method,confirmed)
        sky=validate_sky(incoming.pop('sky_neutralization',None))
        gas=validate_gas(incoming.pop('gas_curves',None))
        cleaned=palette._validate_presets({'state':incoming})['state']
        cleaned.update(bg_neutralize=False,bg_roi=None,sky_roi=None,sky_amount=0,global_hue=0,global_saturation=0)
        cleaned['sky_neutralization']=sky
        cleaned['gas_curves']=gas
        cleaned.update(extraction_method=method,extraction_setup_confirmed=confirmed,response_profile=response)
        object.__setattr__(self,'data',canonical(cleaned))
    def values(self):return json.loads(self.data)

from .vendor.nebula import mixer
import math

def _number(value, lo, hi):
    if (type(value) not in (int, float) or not math.isfinite(value)
            or not lo <= value <= hi):
        raise ValueError('Invalid chromatic adjustment')
    return float(value)

def _rgb(value):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError('Invalid RGB swatch')
    return [_number(v, 0, 1) for v in value]

def chromatic_defaults():
    return dict(reference='original', temperature=0., tint=0., source=None,
                target=[1., .5, 0.], left=24., right=24., intensity=0.)

def validate_chromatic(incoming):
    result = chromatic_defaults()
    if not isinstance(incoming, dict) or set(incoming) - set(result):
        raise ValueError('Invalid chromatic settings')
    result.update(incoming)
    if result['reference'] not in ('original', 'modified'):
        raise ValueError('Invalid color reference')
    for key, lo, hi in (('temperature', -100, 100), ('tint', -100, 100),
                        ('left', 1, 179), ('right', 1, 179), ('intensity', 0, 100)):
        result[key] = _number(result[key], lo, hi)
    result['target'] = _rgb(result['target'])
    if result['source'] is not None:
        result['source'] = _rgb(result['source'])
    return result
@dataclass(frozen=True)
class ColorSettings:
    data:str=canonical(mixer.DEFAULT_PRESETS['No changes'])
    def __post_init__(self):
        if not isinstance(self.data,str):raise ValueError('Invalid Colors parameters')
        values=json.loads(self.data)
        if not isinstance(values,dict):raise ValueError('Invalid Colors sections')
        chromatic = validate_chromatic(values.pop('chromatic', {}))
        if set(values)!={'tone','color','primary'}:raise ValueError('Invalid Colors sections')
        cleaned = mixer._validate_presets({'state':values})['state']
        if chromatic != chromatic_defaults():
            cleaned['chromatic'] = chromatic
        object.__setattr__(self,'data',canonical(cleaned))
    def values(self):return json.loads(self.data)
