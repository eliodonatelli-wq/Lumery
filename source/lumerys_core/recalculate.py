"""Rebuild one connected photographic path in a private session pipeline."""
from dataclasses import replace

from PyQt6.QtCore import QRunnable

from lumerys_shared_masks.chain_state import photographic_modules
from . import freeze, star_separation, syqon
from .model import Cancelled, MODULE_NAMES, Pipeline
from .star_node import StarPair, input_stamp


def rebuild(previous, snapshot, backends, cancel, progress, *, region=None):
    location = 'INPUT'
    def enter(module):
        nonlocal location
        location = f"{MODULE_NAMES[module['kind']]} ({module['id']})"
    try:
        pipeline = region if region is not None else Pipeline(previous.source, previous.metadata)
        pipeline.channel_frames = previous.channel_frames.copy()
        pipeline.display_settings = previous.display_settings
        pipeline.cache_budget = previous.cache_budget
        pipeline.cold_enter = enter
        args = snapshot['state'], snapshot['ghs'], snapshot['integrated']
        modules = [dict((k,v) for k,v in m.items() if k not in ('solo','mask_preview','mask_view'))
                   for m in snapshot['modules']]
        replacements = {}
        for index, module in enumerate(modules):
            if cancel.is_set():
                raise Cancelled()
            if module['bypass']:
                continue
            key, kind, settings = module['id'], module['kind'], module['settings']
            if kind not in ('freeze','separate_stars','syqon'):
                continue
            if region is not None:
                signature = (freeze.signature(pipeline,*args,modules[:index]),settings)
                cached = region.roi_special.get(key)
                if cached and cached[0] == signature:
                    module['settings'] = cached[1]
                    continue
            if kind == 'freeze':
                enter(module)
                updated = freeze.capture(pipeline,*args,photographic_modules(modules[:index+1]),key,cancel,progress)
            elif kind in ('separate_stars','syqon'):
                if kind == 'separate_stars' and settings.crop_only:
                    continue
                upstream = modules[:index]
                native = pipeline.compute_serial(*args,upstream,1,cancel,progress)
                enter(module)
                progress(location)
                pixels, state, offset = native['output'], native['output_state'], native['offset']
                if kind == 'separate_stars':
                    if settings.engine == 'starnet':
                        paths = backends.get(key)
                        if not paths or isinstance(paths,Exception):
                            raise ValueError(str(paths or 'StarNet paths unavailable'))
                        images = star_separation.separate(pixels,settings.crop,*paths,cancel,progress,state=state)
                    else:
                        images = star_separation.separate_axiom(pixels,settings.crop,settings.engine,cancel,progress,state=state)
                    if settings.crop:
                        offset = tuple(a+b for a,b in zip(offset,settings.crop[:2]))
                    stamp = input_stamp(pipeline,*args,photographic_modules(upstream),settings.crop,settings.engine)
                    result = StarPair.capture(stamp,images,offset,state)
                    pipeline.star_pairs[key] = result
                else:
                    stamp = freeze.signature(pipeline,*args,upstream)
                    recipe = settings.recipe()
                    if recipe.model == syqon.STUDIO:
                        if region is not None:
                            raise ValueError('The manual Studio result requires the full image.')
                        original = previous.syqon_results.get(key)
                        if (original is None or original.recipe != recipe or original.token != settings.token
                                or original.input_state != state or original.offset != tuple(offset)
                                or original.native_input != syqon.image_digest(pixels)):
                            raise ValueError('Open SyQon Studio again: its input changed or its session result is unavailable.')
                        result = replace(original, stamp=stamp)
                    else:
                        image = syqon.run(pixels,recipe,state,backends[key],cancel,progress,collect_stars=True)
                        result = syqon.SyqonResult.capture(image,stamp,recipe,state,offset,native_input=pixels)
                    pipeline.syqon_results[key] = result
                updated = replace(settings,token=result.token)
            else:
                continue
            replacements[key] = module['settings'] = updated
            if region is not None:
                if kind=='freeze' and cached:
                    region.freeze_frames.pop(cached[1].token,None)
                    region.freeze_proxies.pop(cached[1].token,None)
                region.roi_special[key] = signature,updated
        output = pipeline.compute_serial(*args,modules,1,cancel,progress)
        del pipeline.cold_enter
        return pipeline, replacements, output
    except Cancelled:
        raise
    except Exception as exc:
        raise ValueError(f'{location} · {exc}') from exc


class RecalculateJob(QRunnable):
    def __init__(self, pipeline, snapshot, backends, cancel, events):
        super().__init__()
        self.args = pipeline, snapshot, backends, cancel, events.progress.emit
        self.events = events

    def run(self):
        try:
            payload = dict(result=rebuild(*self.args))
        except Cancelled:
            payload = dict(error='Recalculation cancelled.')
        except Exception as exc:
            payload = dict(error=str(exc))
        self.events.done.emit(payload)
