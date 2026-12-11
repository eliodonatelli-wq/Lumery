"""Prototype data path. Original engine sources are vendored unchanged."""
from dataclasses import asdict, replace
import hashlib
import json
import threading
import os
from collections import OrderedDict
from time import perf_counter
import numpy as np
from scipy.ndimage import gaussian_filter, zoom
from .vendor.ghs import core as ghs
from .ghs_auto import suggest as suggest_ghs
from .vendor.spatial import processing as spatial
from .vendor.spatial.parameters import Settings as EqualizerSettings
from .vendor.dynamics import core as dynamics
from .vendor.dynamics import analysis as dynamics_analysis
from .vendor.filament.passes import PassPipeline
from .filament_settings import FilamentSettings
from . import filament_wavelet
from .filament_runtime import CachedFilamentPipeline
from .nebula_settings import PaletteSettings,ColorSettings
from .color_runtime import process as process_colors, native_range as color_native_range
from .foraxx import is_foraxx,VERSION as FORAXX_VERSION
from . import nebula_processing
from .sky_background import active as sky_active, VERSION as SKY_VERSION
from .vendor.nebula import mixer as color_engine
from .vendor.parametric import processing as parametric
from .vendor.parametric.parameters import Settings as ParametricSettings, Band as ParametricBand
from .curves import input_histograms,CurveSettings,process as process_curves,VERSION as CURVES_VERSION
from .star_recombine import RecombineSettings, VERSION as RECOMBINE_VERSION, COMPATIBLE_VERSIONS as RECOMBINE_VERSIONS, compose, suggest_stretch
from .star_luminance_mask import build_mask
from .star_recombine_inputs import external_signature as stellar_file_signature, internal_layer, load_registered_rgb
from .star_node import COMPATIBLE_VERSIONS as STAR_VERSIONS, StarSettings, VERSION as STAR_VERSION, valid_pair
from .freeze import FreezeSettings,VERSION as FREEZE_VERSION,frame_view,signature as freeze_signature
from .palette_native import NativePaletteSettings, render as native_palette_render, VERSION as NATIVE_PALETTE_VERSION, COMPATIBLE_VERSIONS as NATIVE_PALETTE_COMPATIBLE_VERSIONS
from . import multichannel_stretch as multichannel
from .palette_native_inputs import signature as native_input_signature, load as native_load_inputs
from . import spectral_extraction as spectral
from . import response_profiles as response_profiles
from .profile_separation import qualify as qualify_response_profile
from .hdr_fusion import HDRFusionSettings, develop as develop_hdr_fusion, mix as mix_hdr_fusion, VERSION as HDR_FUSION_VERSION
from .clahe import ClaheSettings, process as process_clahe, VERSION as CLAHE_VERSION
from .background_neutralization import BackgroundSettings, process as process_background, VERSION as BACKGROUND_VERSION
from .statistical_stretch import StatisticalSettings, process as process_statistical, VERSION as STATISTICAL_VERSION
from .stretch import StretchSettings, evaluate as evaluate_stretch, VERSION as STRETCH_VERSION, COMPATIBLE_VERSIONS as STRETCH_COMPATIBLE_VERSIONS

from lumerys_shared_masks.chain_state import MaskNodeSettings, VERSION as MASKS_VERSION, prepare as prepare_mask, photographic_modules
from lumerys_shared_masks.manual_mask import MaskDocument, Geometry
from lumerys_shared_masks.chain_state import COMPATIBLE_VERSIONS as MASKS_COMPATIBLE_VERSIONS
from lumerys_shared_masks.universal_mask import blend as blend_universal, resolve_bindings

from .syqon import SyqonSettings, VERSION as SYQON_VERSION, STUDIO as SYQON_STUDIO, valid_result

MODULE_NAMES={"multichannel_stretch":"Multichannel Stretch","background_neutralization":"Background Neutralization","syqon":"SyQon","hdr_fusion":"HDR Fusion","masks":"Masks","recombine_stars":"Recombine Stars","separate_stars":"Separate Stars","stretch":"Stretch","statistical":"Statistical Stretch","clahe":"CLAHE","palette_native":"Palette Studio","freeze":"Freeze","curves":"Curves","ghs":"Adaptive GHS","eq":"Spatial Equalizer","compressor":"Multiband Compressor","parametric":"Astro Parametric Equalizer","filament":"Nebula Filament Enhancer","filament_wavelet":"Filament Enhancer","palette":"Nebula Palette","colors":"Nebula Colors & Tone"}

class Cancelled(Exception):
    pass

class Pipeline:
    def __init__(self, image, metadata=None):
        self.source = ghs.prepare(image)
        if self.source.ndim == 3 and self.source.shape[-1] == 1:
            self.source = self.source[..., 0]
        spatial.validate(self.source)  # Explicit common contract: finite mono/RGB.
        self.source.setflags(write=False)
        self.metadata = metadata or {}
        self.analysis = ghs.analyze(self.source)
        self.initial = suggest_ghs(self.source,self.analysis)
        self.display_settings=self.initial
        self._display_curve=None
        self.cache = {}
        self.compressor_references={}
        self.native_palette_cache=OrderedDict()
        self.multichannel_cache=OrderedDict()
        self.clahe_cache=OrderedDict()
        self.statistical_cache=OrderedDict()
        self.hdr_fusion_cache=OrderedDict()
        self.ghs_cache=OrderedDict()
        self.stretch_cache=OrderedDict()
        self.mask_documents=OrderedDict()
        self.serial_caches_by_divisor=OrderedDict()
        self.universal_raw_cache=OrderedDict()
        self.universal_blend_cache=OrderedDict()
        self.star_pairs={}
        self.syqon_results={}
        self.freeze_frames={}
        self.stage_references={}
        self.roi_references=None
        self.channel_frames={}
        self.freeze_proxies={}
        self.filament_cache=OrderedDict()
        try:physical=os.sysconf('SC_PHYS_PAGES')*os.sysconf('SC_PAGE_SIZE')
        except (ValueError,OSError,AttributeError):physical=4*1024**3
        self.cache_budget=max(256*1024**2,min(1024**3,physical//16))
        digest = hashlib.sha256()
        for row in range(0, self.source.shape[0], 192):
            digest.update(self.source[row:row+192].tobytes())
        self.fingerprint = digest.hexdigest()

    def visualize(self,image,state,enabled=True):
        """Fixed source-derived GHS for display only; never used by rendering."""
        if not enabled or state!='linear':return image,False
        if self._display_curve is None:self._display_curve=ghs.build_curve(self.display_settings,self.analysis)
        return ghs.process(image,self._display_curve,self.display_settings),True

    def inferred_state(self):
        chain = self.metadata.get('astrochain', {})
        if isinstance(chain, dict) and chain.get('application') == 'AstroChain Prototype':
            state=chain.get('result_state','unknown')
            return state if state in ('linear','nonlinear') else 'unknown'
        separation = self.metadata.get('star_separation', {})
        if isinstance(separation, dict) and type(separation.get('linear')) is bool:
            return 'linear' if separation['linear'] else 'nonlinear'
        record = self.metadata.get('adaptive_ghs_stretch', {})
        if isinstance(record, dict) and record.get('linear') is False:
            return 'nonlinear'
        return 'unknown'

    def compute(self, state, settings, equalizer, bypass=False, divisor=4,
                cancel=None, progress=None):
        cancel = cancel or threading.Event()
        progress = progress or (lambda message: None)
        def check():
            if cancel.is_set():
                raise Cancelled('Operation cancelled')
        check()
        if state not in ('linear', 'nonlinear'):
            raise ValueError('Confirm in INPUT whether the image is linear or already non-linear.')
        if divisor not in (1, 2, 4, 8):
            raise ValueError('Invalid resolution')
        if state == 'linear' and settings.strength == 0 and settings.black == 0 and settings.color == 1 and settings.output_points == ((0.,0.),(1.,1.)) and not bypass:
            raise ValueError('Identity GHS: data remains linear. Apply a stretch or bypass the equalizer.')
        key = (state, settings if state == 'linear' else None, divisor)
        if self.cache.get('key') != key:
            progress('INPUT · GHS' if state == 'linear' else 'INPUT · GHS skipped')
            # Fixed full-source analysis; actual dimensions define spatial scale.
            sample = reduce_image(self.source,divisor)
            check()
            result = ghs.process(sample, ghs.build_curve(settings, self.analysis), settings) if state == 'linear' else sample
            result.setflags(write=False)
            self.cache = dict(key=key, input=result, engine={})
        check()
        base = self.cache['input']
        progress('Spatial Equalizer' if not bypass else 'Spatial Equalizer · bypass')
        scale = (self.source.shape[0]/base.shape[0], self.source.shape[1]/base.shape[1])
        output, limited = (base, 0.) if bypass else spatial.process(base, equalizer, scale, self.cache['engine'])
        check()
        return base, output, limited

    def project(self, state_index, ghs_settings, eq, bypass, divisor, output):
        return dict(schema=1, application='AstroChain Prototype', source=dict(sha256=self.fingerprint, shape=list(self.source.shape), dtype=self.source.dtype.str), input=dict(state_index=state_index, ghs=asdict(ghs_settings)), module=dict(engine='spatial_equalizer', version='0.1.2', settings=asdict(eq), bypass=bypass), preview_divisor=divisor, output=output, versions=dict(ghs='0.4.1', spatial='0.1.2'))

    def validate_project(self, data):
        if data.get('schema') != 1 or data.get('application') != 'AstroChain Prototype':
            raise ValueError('Unsupported project')
        if data['source']['sha256'] != self.fingerprint:
            raise ValueError('This project belongs to a different image. Open and select the correct source.')
        if data['versions'] != dict(ghs='0.4.1', spatial='0.1.2'):
            raise ValueError('Incompatible engine versions')
        p = dict(data['input']['ghs'])
        p['output_points'] = tuple(tuple(v) for v in p['output_points'])
        gs = ghs.Settings(**p)
        ghs.check(gs)
        p = dict(data['module']['settings']); p['gains'] = tuple(p['gains'])
        eq = EqualizerSettings(**p)
        if data['input']['state_index'] not in (0, 1, 2) or data['preview_divisor'] not in (1, 2, 4, 8):
            raise ValueError('Invalid state or resolution')
        if type(data['module']['bypass']) is not bool:
            raise ValueError('Invalid bypass')
        if data['module']['engine'] != 'spatial_equalizer' or data['module']['version'] != '0.1.2':
            raise ValueError('Unsupported module')
        if data['output'].get('format') not in ('Host document', 'Documento AstroSuite', 'FITS float32', 'FITS float64'):
            raise ValueError('Unsupported format')
        return gs, eq

    def _external_input_signature(self, module, upstream):
        if module['bypass']:
            return ()
        settings = module['settings']
        if module['kind'] == 'multichannel_stretch':
            signatures = native_input_signature(settings, self.channel_frames)
            document_ids = {f'snapshot:{ref[1]}':ref[2] for ref in settings.channel_snapshots}
            sources = [document_ids.get(path, path) for _,path,_ in signatures]
            if len(set(sources)) != len(sources):
                raise ValueError('Select a different registered source for each gas.')
            return signatures
        if module['kind'] == 'palette_native':
            if settings.gas_from or multichannel.predecessor(upstream,len(upstream)):
                return ()
            return native_input_signature(settings, self.channel_frames)
        if module['kind'] == 'recombine_stars':
            if settings.document_title:
                frame = module.get('stellar_frame')
                return frame[0] if frame is not None else None
            if settings.path:
                return stellar_file_signature(settings.path)
            return tuple((node['id'], node['settings'].token)
                         for node in upstream if node['kind'] in ('separate_stars','syqon'))
        return ()

    def _native_prefix(self, modules):
        return tuple(
            (module['id'], module['kind'], module['settings'], module['bypass'],
             module.get('force', False), module.get('auto_reference', True),
             self._external_input_signature(module, modules[:index]))
            for index, module in enumerate(modules)
        )

    def reference_key(self,state,ghs,integrated,upstream,module):
        settings=module['settings']
        if module['kind']=='multichannel_stretch':
            options=settings.source_key()
        elif module['kind']=='colors':
            options=None
        elif module['kind']=='background_neutralization':
            options=settings.method,settings.roi
        else:
            options=settings
        return (self.fingerprint,state,ghs if integrated else None,self._native_prefix(upstream),
                self._external_input_signature(module,upstream),options)

    def side_planes(self,settings,signature):
        planes=native_load_inputs(settings,signature,self.channel_frames)
        box=getattr(self,'roi_box',None)
        if planes is None or box is None:return planes
        x,y,r,b=box
        if any(v.shape[:2]!=self.roi_full_shape for v in planes.values()):
            raise ValueError('External gas geometry differs from the full image.')
        return {k:v[y:b,x:r] for k,v in planes.items()}

    def compute_serial(self, state, input_settings, integrated_ghs, modules, divisor=4, cancel=None, progress=None, allow_partial=False):
        cancel = cancel or threading.Event()
        progress = progress or (lambda text: None)
        if state not in ('linear','nonlinear'):
            raise ValueError('Open INPUT and confirm Linear or Already non-linear.')
        if divisor not in (1,2,4,8):raise ValueError('Invalid resolution')
        if cancel.is_set(): raise Cancelled()
        bindings = resolve_bindings(modules)
        # Interactive previews run at the requested proxy resolution.
        # Native calibration parity needs shared references, not a full-chain
        # native render on each control change.
        use_input = integrated_ghs and state == 'linear'
        checkpoint=next((i for i in range(len(modules)-1,-1,-1) if modules[i]['kind']=='freeze' and not modules[i]['bypass'] and modules[i]['settings'].token),None)
        notes=[];diagnostics={}; geometries={}; offsets={}
        handoff=None;gas_outputs={}
        native_shape=self.source.shape
        offset=(0,0)
        if checkpoint is None:
            base, _, _ = self.compute('linear' if use_input else 'nonlinear', input_settings, EqualizerSettings(), True, divisor, cancel, progress)
            current=base
            current_state='nonlinear' if use_input and not identity_ghs(input_settings) else state
            stages={'input':base};states={'input':current_state}
            previous_key=(self.fingerprint,divisor,state,integrated_ghs,input_settings if use_input else None)
            start=0;new=[]
        else:
            frozen=modules[checkpoint];settings=frozen['settings']
            current=frame_view(self,settings,divisor);current_state=settings.state
            # INPUT previews are requested with an empty module list. No upstream
            # image processing runs here; base denotes this checkpoint's ingress.
            base=current;stages={frozen['id']:current};states={frozen['id']:current_state}
            native_shape=self.freeze_frames[settings.token].shape
            offset=settings.offset
            geometries[frozen['id']]=native_shape
            offsets[frozen['id']]=offset
            previous_key=('freeze',settings.token,divisor);start=checkpoint+1;new=[None]*start
            stale=settings.signature!=freeze_signature(self,state,input_settings,integrated_ghs,photographic_modules(modules[:checkpoint]))
            diagnostics[frozen['id']]=dict(frozen=True,stale=stale,shape=list(self.freeze_frames[settings.token].shape),bytes=self.freeze_frames[settings.token].nbytes)
            notes.append('Freeze: native pixels pinned; upstream skipped'+(' · upstream changed: update manually' if stale else ''))
        old=self.serial_caches_by_divisor.get(divisor,getattr(self,'serial_cache',[]));used=0
        cold_enter = getattr(self, "cold_enter", None)
        for index,module in enumerate(modules[start:],start):
            if cold_enter is not None: cold_enter(module)
            if cancel.is_set(): raise Cancelled()
            syqon_result = None
            if module['kind']=='syqon' and not module['bypass']:
                syqon_result=valid_result(self,state,input_settings,integrated_ghs,modules[:index],module)
                if syqon_result is None:
                    message=('SyQon: Open SyQon Studio for the current input, or enable Bypass.'
                             if module['settings'].model==SYQON_STUDIO else
                             'SyQon: Run is required for the current native input and settings, or enable Bypass.')
                    if not allow_partial:raise ValueError(message)
                    return dict(base=base,output=current,stages=stages,states=states,output_state=current_state,
                                notes=notes,diagnostics=diagnostics,processing_error=message,
                                last_valid=modules[index-1]['id'] if index else 'INPUT',native_shape=native_shape,
                                geometries=geometries,offsets=offsets,offset=offset)
            pair = None
            if module['kind']=='separate_stars' and not module['bypass'] and not module['settings'].crop_only:
                pair = valid_pair(self,state,input_settings,integrated_ghs,photographic_modules(modules[:index]),module)
                if pair is None or pair.state != current_state:
                    message = 'Open Separate Stars and run separation for the current input and crop.'
                    if not allow_partial:
                        raise ValueError(message)
                    return dict(base=base, output=current, stages=stages, states=states,
                                output_state=current_state, notes=notes, diagnostics=diagnostics,
                                processing_error=message, last_valid=modules[index-1]['id'] if index else 'INPUT',
                                native_shape=native_shape, geometries=geometries, offsets=offsets, offset=offset)
            binding = bindings.get(module['id'])
            automatically_skipped = (current_state == 'nonlinear' and (module['kind'] == 'hdr_fusion'
                                      or (module['kind'] in ('ghs','statistical') and not module.get('force',False))))
            masked = binding is not None and not module['bypass'] and not automatically_skipped
            native_proxy = masked and divisor != 1
            ingress_shape=native_shape
            incoming=handoff if module['kind']=='palette_native' and not module['bypass'] else None
            if module['kind']=='palette_native' and not module['bypass']:
                expected=module['settings'].gas_from
                if expected and (incoming is None or incoming.producer!=expected):
                    raise ValueError('Saved Palette Studio gas source is unavailable. Reconnect its Multichannel Stretch node directly or choose regular inputs.')
                if incoming is not None and masked:
                    raise ValueError('A universal mask cannot blend Palette Studio when using direct gas handoff in this DEV.')
            external_signature=self._external_input_signature(module,modules[:index])
            if module['kind']=='palette_native' and incoming is None and not module['bypass']:
                external_signature=native_input_signature(module['settings'],self.channel_frames)
            key_settings = replace(module['settings'], apply_next=False, intensity=1.0) if module['kind']=='masks' else module['settings']
            key=(previous_key,module['id'],module['kind'],key_settings,module['bypass'],module.get('force',False),module.get('auto_reference',True),external_signature)
            if module['kind']=='stretch' and 'mask_preview' in module:
                key += (module['mask_preview'],)
            if native_proxy:
                key += ('universal-native-proxy', binding.signature)
            record=old[index] if index<len(old) and old[index] is not None and old[index]['key']==key else None
            if record is None and masked and divisor == 1:
                record = self.universal_raw_cache.pop(key, None)
            result_cached=record is not None
            progress(f'{index+1}/{len(modules)} · '+MODULE_NAMES.get(module['kind'],module['kind'])+(' · cached result' if result_cached else ''))
            ingress=current
            gas_bundle=None
            if record is None and native_proxy:
                # The recursive native call already blends once. Reduce its R,
                # never the independent I/P/M planes and never blend it again.
                native = self.compute_serial(state, input_settings, integrated_ghs,
                                             modules[:index+1], 1, cancel, progress,
                                             allow_partial=allow_partial)
                if native.get('processing_error'):
                    return native
                record = dict(key=key, output=reduce_image(native['output'],divisor),
                              state=native['output_state'], note='', engine={},
                              diagnostic=native['diagnostics'].get(module['id'],{}),
                              universal_precomposited=True)
            if record is None:
                prior=old[index] if index<len(old) and old[index] is not None and old[index]['key'][0]==previous_key and old[index]['key'][2]==module['kind'] else None
                engine=prior.get('engine',{}) if prior else {}; output=current; next_state=current_state; note='';diagnostic={}
                if not module['bypass']:
                    if module['kind']=='separate_stars' and module['settings'].crop_only:
                        native = current if divisor == 1 else self.compute_serial(
                            state,input_settings,integrated_ghs,modules[:index],1,cancel,progress)['output']
                        crop = module['settings'].crop
                        if crop is not None:
                            x,y,right,bottom = crop
                            if right > native.shape[1] or bottom > native.shape[0]:
                                raise ValueError('Crop exceeds the current input dimensions.')
                            native = native[y:bottom,x:right]
                        output = reduce_image(native,divisor)
                    elif pair is not None:
                        output=reduce_image(pair.images[0],divisor)
                    elif module['kind'] == 'recombine_stars':
                        settings = module['settings']
                        try:
                            if divisor != 1:
                                native = self.compute_serial(
                                    state, input_settings, integrated_ghs, modules[:index + 1],
                                    1, cancel, progress)
                                output = reduce_image(native['output'], divisor)
                                next_state = native['output_state']
                                diagnostic = native['diagnostics'][module['id']]
                            else:
                                blend, stellar_source = 'additive', 'Registered stellar layer'
                                if settings.document_title:
                                    frame = module.get('stellar_frame')
                                    if frame is None:
                                        raise ValueError('Select the open AstroSuite stellar document again.')
                                    source_key, stars = frame
                                    if stars.shape[:2] != native_shape[:2]:
                                        raise ValueError('Stellar and starless pixel grids differ.')
                                    linear = settings.external_linear
                                elif settings.path:
                                    source_key = (external_signature, native_shape[:2])
                                    if engine.get('stellar_key') != source_key:
                                        grid=module.get('roi_stellar_grid')
                                        if grid:
                                            shape,(left,top,right,bottom)=grid
                                            stars, algo = load_registered_rgb(settings.path,shape,with_blend=True)
                                            stars=stars[top:bottom,left:right]
                                        else:
                                            stars, algo=load_registered_rgb(settings.path,native_shape,with_blend=True)
                                        engine = dict(engine, stellar_key=source_key, stellar_data=stars, stellar_blend=algo)
                                    stars = engine['stellar_data']
                                    blend = engine['stellar_blend']
                                    linear = settings.external_linear
                                else:
                                    stars, linear, source_key, blend, stellar_source = internal_layer(
                                        self, state, input_settings, integrated_ghs,
                                        photographic_modules(modules[:index]), native_shape, offset)
                                strength = 0.
                                if settings.mode == 'manual':
                                    strength = settings.stretch
                                elif settings.mode == 'auto' and linear and blend == 'additive':
                                    if engine.get('stretch_key') != source_key:
                                        engine = dict(engine, stretch_key=source_key, strength=suggest_stretch(stars))
                                    strength = engine['strength']
                                def check_cancel():
                                    if cancel.is_set():
                                        raise Cancelled()
                                mask = None
                                if settings.mask_enabled:
                                    if engine.get('mask_contrast') != settings.mask_contrast:
                                        progress('Recombine Stars · luminance mask')
                                        mask = build_mask(current, settings.mask_contrast, check_cancel)
                                        engine = dict(engine, mask_contrast=settings.mask_contrast, mask=mask)
                                    else:
                                        mask = engine['mask']
                                output = compose(current, stars, strength, settings.intensity,
                                                 settings.protect, check_cancel, mask=mask,
                                                 attenuation=settings.attenuation, saturation=settings.saturation, blend=blend)
                                if settings.intensity and (strength or not linear or settings.protect):
                                    next_state = 'nonlinear'
                                diagnostic = dict(strength=strength, mask=mask, stellar_source=stellar_source, blend=blend)
                        except ValueError as exc:
                            if not allow_partial:
                                raise
                            return dict(base=base, output=current, stages=stages, states=states,
                                        output_state=current_state, notes=notes, diagnostics=diagnostics,
                                        processing_error=str(exc), last_valid=modules[index - 1]['id'] if index else 'INPUT',
                                        native_shape=native_shape, geometries=geometries, offsets=offsets, offset=offset)
                    elif module['kind']=='masks':
                        settings = module['settings']
                        if settings.automatic.enabled:
                            # Mask-only native evaluation never replaces the photo
                            # flowing at the requested preview resolution.
                            native = None
                            if divisor != 1:
                                native = self.compute_serial(state, input_settings, integrated_ghs,
                                                             modules[:index], 1, cancel, progress)
                            mask_input = native['output'] if native is not None else current
                            mask_offset = native['offset'] if native is not None else offset
                            geometry = Geometry(tuple(mask_input.shape[:2]), tuple(mask_offset), self.fingerprint)
                            progress('Masks · native luminance mask')
                            previous = self.mask_documents.get(module['id'])
                            try:
                                doc = prepare_mask(mask_input, settings, geometry, cancel, previous)
                                if cancel.is_set() or doc is None:
                                    raise Cancelled()
                                self.mask_documents[module['id']] = doc
                                self.mask_documents.move_to_end(module['id'])
                                diagnostic = dict(mask_document=doc, mask_settings=settings)
                            except ValueError as exc:
                                # This auxiliary node must never block or alter
                                # downstream photographic processing.
                                diagnostic = dict(error=str(exc), mask_settings=settings)
                    elif module['kind']=='syqon':
                        output=syqon_result.chain_pixels(reduce_image(syqon_result.image,divisor))
                        next_state=syqon_result.state
                        note='SyQon · '+('Studio' if module['settings'].model==SYQON_STUDIO else module['settings'].model)+' · native cached result'
                    elif module['kind']=='freeze':
                        note='Freeze live · capture to pin a native image'
                    elif module['kind']=='stretch':
                        from .stretch import active_pass
                        if 'mask_preview' in module or any(map(active_pass, module['settings'].passes)):
                            prefix = self._native_prefix(modules[:index])
                            native_key = (self.fingerprint, state, integrated_ghs,
                                          input_settings if use_input else None, prefix, module['id'])
                            native = current if divisor == 1 else self.compute_serial(
                                state, input_settings, integrated_ghs, modules[:index],
                                1, cancel, progress)['output']
                            rgb, next_state = evaluate_stretch(
                                native, current_state, module['settings'], native_key,
                                self.stretch_cache, self.cache_budget, cancel, progress,
                                mask_preview=module.get('mask_preview'), diagnostics=diagnostic, mask_offset=offset)
                            output = reduce_image(rgb, divisor)
                    elif module['kind']=='ghs':
                        if current_state=='nonlinear' and not module.get('force',False):
                            note='GHS automatically skipped: data is already non-linear'
                        else:
                            prefix=self._native_prefix(modules[:index])
                            native_key=(self.fingerprint,state,input_settings if integrated_ghs else None,integrated_ghs,prefix,module['settings'])
                            prepared=self.ghs_cache.pop(module['id'],None)
                            if prepared is None or prepared[0]!=native_key:
                                progress('GHS · preparing native ingress')
                                native=current if divisor==1 else self.compute_serial(state,input_settings,integrated_ghs,modules[:index],1,cancel,progress)['output']
                                analysis=(self.roi_references or {}).get(module['id'])
                                if analysis is None:analysis=ghs.analyze(native)
                                if self.roi_references is None:
                                    self.stage_references[module['id']]=(self.reference_key(state,input_settings,integrated_ghs,modules[:index],module),analysis)
                                rgb=ghs.process(native,ghs.build_curve(module['settings'],analysis),module['settings'])
                                rgb.setflags(write=False)
                            else:rgb=prepared[1]
                            self.ghs_cache[module['id']]=(native_key,rgb)
                            while self.ghs_cache and buffer_bytes(self.ghs_cache)>self.cache_budget:self.ghs_cache.popitem(last=False)
                            output=reduce_image(rgb,divisor)
                            if not identity_ghs(module['settings']): next_state='nonlinear'
                    elif module['kind'] == 'background_neutralization':
                        if divisor == 1:
                            if self.roi_references is None:
                                output, diagnostic = process_background(current,module['settings'],cancel)
                                self.stage_references[module['id']]=(self.reference_key(state,input_settings,integrated_ghs,modules[:index],module),diagnostic)
                            else:
                                ref=self.roi_references.get(module['id'])
                                if ref and 'background' in ref:
                                    output,diagnostic=process_background(current,module['settings'],cancel,reference=ref)
                                else:
                                    output,diagnostic=current,dict(message='Full sky reference unavailable; correction pending.')
                        else:
                            native = self.compute_serial(state, input_settings, integrated_ghs,
                                                         modules[:index+1], 1, cancel, progress)
                            output = reduce_image(native['output'], divisor)
                            diagnostic = native['diagnostics'][module['id']]
                        if diagnostic.get('message'):
                            note = 'Background Neutralization · ' + diagnostic['message']
                    elif module['kind']=='statistical':
                        if current_state=='nonlinear' and not module.get('force',False):
                            note='Statistical Stretch automatically skipped: data is already non-linear'
                            diagnostic=dict(skipped=True)
                        else:
                            prefix=self._native_prefix(modules[:index])
                            native_key=(self.fingerprint,state,input_settings if integrated_ghs else None,integrated_ghs,prefix,module['settings'])
                            prepared=self.statistical_cache.pop(module['id'],None)
                            if prepared is None or prepared[0]!=native_key:
                                progress('Statistical Stretch · preparing native ingress')
                                native=current if divisor==1 else self.compute_serial(state,input_settings,integrated_ghs,modules[:index],1,cancel,progress)['output']
                                ref=(self.roi_references or {}).get(module['id'])
                                rgb,diagnostic=process_statistical(native,module['settings'],cancel,**({'full_reference':ref} if ref else {}))
                                rgb.setflags(write=False)
                            else:_,rgb,diagnostic=prepared
                            if self.roi_references is None:
                                self.stage_references[module['id']]=(self.reference_key(state,input_settings,integrated_ghs,modules[:index],module),diagnostic)
                            self.statistical_cache[module['id']]=(native_key,rgb,diagnostic)
                            while self.statistical_cache and buffer_bytes(self.statistical_cache)>self.cache_budget:
                                self.statistical_cache.popitem(last=False)
                            output=reduce_image(rgb,divisor);next_state='nonlinear'
                            note='Statistical Stretch · native calculation; output in [0, 1]'
                            diagnostic=dict(diagnostic,native_shape=list(rgb.shape))
                    elif module['kind']=='hdr_fusion':
                        if current_state == 'nonlinear':
                            note = 'HDR Fusion automatically skipped: data is already non-linear'
                        else:
                            settings = module['settings']
                            blend = settings.channel_blend if current.ndim == 3 else 0.0
                            modes = (True,) if blend == 0 else (False,) if blend == 1 else (True, False)
                            prefix = self._native_prefix(modules[:index])
                            native_key = (self.fingerprint, state, integrated_ghs,
                                          input_settings if use_input else None, prefix)
                            native = current if divisor == 1 else None
                            results = []
                            for linked in modes:
                                cache_id = (module['id'], linked)
                                prepared = self.hdr_fusion_cache.pop(cache_id, None)
                                if prepared is None or prepared[0] != native_key:
                                    progress('HDR Fusion · developing five native stretches')
                                    if native is None:
                                        native = self.compute_serial(
                                            state, input_settings, integrated_ghs, modules[:index],
                                            1, cancel, progress)['output']
                                    middle, fused = develop_hdr_fusion(native, cancel, linked=linked)
                                    middle.setflags(write=False)
                                    fused.setflags(write=False)
                                else:
                                    _, middle, fused = prepared
                                self.hdr_fusion_cache[cache_id] = (native_key, middle, fused)
                                results.append(mix_hdr_fusion(middle, fused, settings.strength))
                            while self.hdr_fusion_cache and buffer_bytes(self.hdr_fusion_cache) > self.cache_budget:
                                self.hdr_fusion_cache.popitem(last=False)
                            combined = results[0] if len(results) == 1 else mix_hdr_fusion(*results, blend)
                            output = reduce_image(combined, divisor)
                            next_state = 'nonlinear'
                            note = 'HDR Fusion · five Statistical Stretches at native resolution'
                    elif module['kind']=='clahe':
                        settings=module['settings']
                        if not settings.identity():
                            if current_state!='nonlinear':
                                raise ValueError('CLAHE requires non-linear data. Add an active stretch before CLAHE.')
                            prefix=self._native_prefix(modules[:index])
                            native_key=(self.fingerprint,state,input_settings if integrated_ghs else None,integrated_ghs,prefix,settings)
                            prepared=self.clahe_cache.pop(module['id'],None)
                            if prepared is None or prepared[0]!=native_key:
                                progress('CLAHE · preparing native ingress')
                                native=current if divisor==1 else self.compute_serial(state,input_settings,integrated_ghs,modules[:index],1,cancel,progress)['output']
                                rgb=process_clahe(native,settings,cancel)
                                rgb.setflags(write=False)
                            else:rgb=prepared[1]
                            self.clahe_cache[module['id']]=(native_key,rgb)
                            while self.clahe_cache and buffer_bytes(self.clahe_cache)>self.cache_budget:
                                self.clahe_cache.popitem(last=False)
                            output=reduce_image(rgb,divisor)
                            note='CLAHE · native calculation; RGB ratios preserved; exact black unchanged'
                    elif module['kind']=='curves':
                        output=process_curves(current,module['settings'],cancel)
                        if not module['settings'].identity():next_state='nonlinear'
                    elif module['kind']=='eq':
                        # The unmodified DCT engine accepts finite float linear and non-linear data.
                        scale=(native_shape[0]/current.shape[0],native_shape[1]/current.shape[1])
                        output,_=spatial.process(current,module['settings'],scale,engine)
                    elif module['kind']=='multichannel_stretch':
                        settings=module['settings']
                        prefix=self._native_prefix(modules[:index])
                        dependency=(state,input_settings if integrated_ghs else None,integrated_ghs,prefix)
                        if settings.source=='fits_channels':
                            dependency=None
                        scope=(dependency,settings.source_key(),external_signature)
                        cached=self.multichannel_cache.pop(module['id'],None)
                        work=cached[1] if cached is not None and cached[0]==scope else {}
                        native=current if divisor==1 else self.compute_serial(
                            state,input_settings,integrated_ghs,modules[:index],1,cancel,progress)['output']
                        if self.roi_references is not None and module['id'] in self.roi_references:
                            work['analysis']=self.roi_references[module['id']]
                        try:
                            rgb,gas_bundle,diagnostic=multichannel.render(native,settings,
                                lambda:self.side_planes(settings,external_signature),
                                work,module['id'],offset,current_state,cancel)
                        finally:
                            self.multichannel_cache[module['id']]=(scope,work)
                            while self.multichannel_cache and buffer_bytes(self.multichannel_cache)>self.cache_budget//2:
                                self.multichannel_cache.popitem(last=False)
                        if self.roi_references is None:
                            self.stage_references[module['id']]=(self.reference_key(state,input_settings,integrated_ghs,modules[:index],module),work['analysis'])
                        output=reduce_image(rgb,divisor)
                        next_state='nonlinear'
                        note='Multichannel Stretch · native HOO/SHO and separate gases'
                    elif module['kind']=='palette_native':
                        gas_bundle=incoming
                        if incoming is None and module['settings'].extraction_method==response_profiles.METHOD and current_state!='linear' and qualify_response_profile(module['settings'].response_profile)['hbeta_separated']:
                            raise ValueError('Hβ separation requires linear RGB ingress. Remove upstream stretching or use a two-component filter/current matrix.')
                        if incoming is None:module['settings'].require_foraxx_state(current_state)
                        prefix=self._native_prefix(modules[:index])
                        native_key=(state,input_settings if integrated_ghs else None,integrated_ghs,prefix,module['settings'],external_signature,incoming.producer if incoming is not None else None)
                        prepared=self.native_palette_cache.get(module['id'])
                        if prepared is None or prepared[0]!=native_key:
                            progress('Palette Studio · preparing native ingress')
                            ref=self.roi_references.get(module['id']) if self.roi_references else None
                            ref_args={'reference':ref} if ref else {}
                            if incoming is None:
                                native=current if divisor==1 else self.compute_serial(state,input_settings,integrated_ghs,modules[:index],1,cancel,progress)['output']
                                channels=self.side_planes(module['settings'],external_signature)
                                rgb,diagnostic=native_palette_render(native,module['settings'],channels,cancel,**ref_args)
                            else:
                                rgb,diagnostic=native_palette_render(None,module['settings'],cancel=cancel,prepared=incoming,**ref_args)
                            rgb.setflags(write=False)
                            self.native_palette_cache[module['id']]=(native_key,rgb,diagnostic)
                            while len(self.native_palette_cache)>1 and buffer_bytes(self.native_palette_cache)>self.cache_budget:
                                self.native_palette_cache.popitem(last=False)
                        else:_,rgb,diagnostic=prepared
                        if self.roi_references is None:
                            ref={k:diagnostic[k] for k in ('foraxx_common_scale','sky_rgb','sky_white','neutral_level','gas_statistics') if k in diagnostic}
                            self.stage_references[module['id']]=(self.reference_key(state,input_settings,integrated_ghs,modules[:index],module),ref)
                        output=reduce_image(rgb,divisor)
                        if module['settings'].source=='fits_channels':next_state='nonlinear' if module['settings'].fits_nonlinear else 'linear'
                        if incoming is not None or module['settings'].nonlinear():next_state='nonlinear'
                        diagnostic=dict(diagnostic,native_shape=list(rgb.shape),external_inputs=external_signature)
                        note='Palette Studio · gases from Multichannel Stretch' if incoming is not None else 'Palette Studio · native render; reduced RGB preview. '+('Artificial SII.' if module['settings'].synthetic else 'RGB gas estimates.' if module['settings'].source=='rgb_estimate' else 'Registered FITS channels; alignment confirmed by user.')
                    elif module['kind']=='palette':
                        if is_foraxx(module['settings'].values()['view_a']) and current_state!='nonlinear':
                            raise ValueError('Foraxx requires non-linear data: insert an active GHS node before Nebula Palette, or select a classic palette.')
                        if module['settings'].values()['extraction_method'] in (spectral.METHOD,response_profiles.METHOD):
                            prefix=self._native_prefix(modules[:index])
                            native_key=('spectral-legacy',state,input_settings if integrated_ghs else None,integrated_ghs,prefix,module['settings'])
                            prepared=self.native_palette_cache.get(module['id'])
                            if prepared is None or prepared[0]!=native_key:
                                native=current if divisor==1 else self.compute_serial(state,input_settings,integrated_ghs,modules[:index],1,cancel,progress)['output']
                                rgb,diagnostic=nebula_processing.process(native,module['settings'],engine,current_state)
                                rgb.setflags(write=False)
                                self.native_palette_cache[module['id']]=(native_key,rgb,diagnostic)
                                while len(self.native_palette_cache)>1 and buffer_bytes(self.native_palette_cache)>self.cache_budget:self.native_palette_cache.popitem(last=False)
                            else:_,rgb,diagnostic=prepared
                            output=reduce_image(rgb,divisor)
                        else:output,diagnostic=nebula_processing.process(current,module['settings'],engine,current_state)
                        note='Nebula Palette: data mapped to RGB 0–1 with a shared offset/divisor; no stretch. Synthetic SII.'
                    elif module['kind']=='colors':
                        values=module['settings'].values()
                        ref_key=self.reference_key(state,input_settings,integrated_ghs,modules[:index],module)
                        ref=(self.roi_references or {}).get(module['id'])
                        if ref is None and (divisor == 1 or 'chromatic' in values):
                            cached=self.stage_references.get(module['id'])
                            if cached and cached[0]==ref_key:
                                ref=cached[1]
                            else:
                                native=current if divisor == 1 else self.compute_serial(
                                    state,input_settings,integrated_ghs,modules[:index],1,cancel,progress)['output']
                                ref=color_native_range(native)
                                if self.roi_references is None:
                                    self.stage_references[module['id']]=(ref_key,ref)
                        # No change to legacy preview normalization.
                        if 'chromatic' not in values and self.roi_references is None:
                            ref=None
                        def check_colors():
                            if cancel.is_set():raise Cancelled()
                        output=process_colors(current,values,engine,working_range=ref,check=check_colors)
                        diagnostic={'color_range':ref}
                        if any(values['tone'].get(k,0)!=0 for k in ('highlights','shadows','whites','blacks')):next_state='nonlinear'
                    elif module['kind']=='filament_wavelet':
                        settings=module['settings']
                        analysis_key=(previous_key,divisor)
                        def check_wavelet():
                            if cancel.is_set():raise Cancelled()
                        progress('Filament Enhancer')
                        started=perf_counter()
                        output,band_cache=filament_wavelet.apply(current,settings,divisor,
                            engine.get('band_cache') if engine.get('analysis_key')==analysis_key else None,
                            cache_limit=min(self.cache_budget//3,240*1024**2),check=check_wavelet)
                        engine['analysis_key']=analysis_key
                        engine['band_cache']=band_cache
                        diagnostic=dict(elapsed=perf_counter()-started,divisor=divisor)
                        note='Filament Enhancer: check appearance at Full resolution.' if divisor!=1 else ''
                    elif module['kind']=='filament':
                        settings=module['settings']
                        if min(current.shape[:2])<32 and settings.passes and settings.global_amount and any((settings.fine,settings.extended,settings.diffuse,settings.local_contrast)):
                            raise ValueError('Nebula Filament requires at least 32 pixels per side: choose a higher preview resolution.')
                        analysis_key=(module['id'],previous_key,settings.protect_stars)
                        pipeline=self.filament_cache.pop(analysis_key,None)
                        if pipeline is None:
                            candidate=engine.get('pipeline')
                            pipeline=candidate if engine.get('analysis_key')==analysis_key else CachedFilamentPipeline(current,settings.protect_stars)
                        engine['pipeline']=pipeline;engine['analysis_key']=analysis_key
                        reused=pipeline.first is not None
                        if reused:progress('Nebula Filament · cached structural analysis')
                        def tell(message):
                            if cancel.is_set():raise Cancelled()
                            progress('Nebula Filament · '+('proxy: ' if divisor!=1 else '')+message)
                        started=perf_counter()
                        output=pipeline.render(*settings.parameters(),progress=tell)
                        elapsed=perf_counter()-started
                        if cancel.is_set():raise Cancelled()
                        self.filament_cache[analysis_key]=pipeline
                        while sum(buffer_bytes(v) for v in self.filament_cache.values())>self.cache_budget:
                            self.filament_cache.popitem(last=False)
                        diagnostic=dict(cache_bytes=pipeline.cache_bytes,seconds=pipeline.seconds,divisor=divisor,elapsed=elapsed,analysis_reused=reused)
                        note='Nebula Filament: approximate proxy; detection and scales vary with resolution. Check Full.' if divisor!=1 else ''
                    elif module['kind']=='parametric':
                        scale=(native_shape[0]/current.shape[0],native_shape[1]/current.shape[1])
                        output,guarded=parametric.process(current,module['settings'],scale,engine)
                        diagnostic=dict(guarded_percent=guarded)
                    elif module['kind']=='compressor':
                        settings=module['settings'];reference=settings.reference
                        if module.get('auto_reference',True):
                            prefix=self._native_prefix(modules[:index])
                            reference_key=(state,input_settings if integrated_ghs else None,integrated_ghs,prefix)
                            prepared=self.compressor_references.get(module['id'])
                            if prepared is None or prepared[0]!=reference_key:
                                progress('Preparing native reference · compressor')
                                native=current if divisor==1 else self.compute_serial(state,input_settings,integrated_ghs,modules[:index],1,cancel,progress)['output']
                                reference=(self.roi_references or {}).get(module['id'])
                                if reference is None:reference=dynamics.reference_level(native)
                                if self.roi_references is None:
                                    self.stage_references[module['id']]=(self.reference_key(state,input_settings,integrated_ghs,modules[:index],module),reference)
                                self.compressor_references[module['id']]=(reference_key,reference)
                            else:reference=prepared[1]
                        factor=float(np.sqrt((native_shape[0]/current.shape[0])*(native_shape[1]/current.shape[1])))
                        effective=replace(settings,reference=reference,crossovers=tuple(max(2.+i*.01,x/factor) for i,x in enumerate(settings.crossovers)),spatial_response=settings.spatial_response/factor)
                        output,diagnostic=dynamics.process(current,effective,engine)
                        diagnostic=dict(diagnostic,reference=reference)
                    else: raise ValueError('Unknown engine')
                if module['kind']=='curves':
                    if engine.get('hist_source') is not current:
                        engine['histograms']=input_histograms(current);engine['hist_source']=current
                    diagnostic=dict(input_histograms=engine['histograms'],output_histograms=engine['histograms'] if output is current else input_histograms(output))
                output.setflags(write=False)
                record=dict(key=key,output=output,state=next_state,note=note,engine=engine,diagnostic=diagnostic)
                if gas_bundle is not None:
                    record['gas_bundle']=gas_bundle
            raw_record = record
            if module['kind'] == 'masks':
                record = dict(record, diagnostic=dict(record.get('diagnostic',{}), mask_settings=module['settings']))
            if masked and not record.get('universal_precomposited'):
                self.universal_raw_cache[key] = raw_record
                self.universal_raw_cache.move_to_end(key)
                mixed_key = ('universal-mixed', key, binding.signature)
                prepared = self.universal_blend_cache.pop(mixed_key, None)
                blend_cached = prepared is not None
                try:
                    mask_diagnostic = diagnostics.get(binding.mask_id,{})
                    document = mask_diagnostic.get('mask_document')
                    if document is None or mask_diagnostic.get('error'):
                        raise ValueError(mask_diagnostic.get('error') or 'Universal mask pixels are unavailable.')
                    if prepared is None:
                        mask = document.final()
                        geometry = Geometry(tuple(ingress.shape[:2]),tuple(offset),self.fingerprint)
                        processed_geometry = Geometry(tuple(record['output'].shape[:2]),tuple(offset),self.fingerprint)
                        mixed = blend_universal(ingress, record['output'], mask,
                                                ingress_geometry=geometry,
                                                processed_geometry=processed_geometry,
                                                mask_geometry=document.geometry,
                                                intensity=binding.settings.intensity)
                        if binding.settings.intensity == 0 or not mask.any():
                            mixed_state = current_state
                        elif binding.settings.intensity == 1 and np.all(mask == 1):
                            mixed_state = record['state']
                        else:
                            mixed_state = 'nonlinear' if 'nonlinear' in (current_state,record['state']) else record['state']
                        mixed.setflags(write=False)
                        prepared = (mixed,mixed_state)
                    if cancel.is_set():
                        raise Cancelled()
                    self.universal_blend_cache[mixed_key] = prepared
                    mixed,mixed_state = prepared
                    effective_diagnostic = dict(record.get('diagnostic',{}), universal_mask=dict(
                        source=binding.mask_id, target=module['id'], intensity=float(binding.settings.intensity),
                        raw_cached=result_cached, blend_cached=blend_cached, native=True))
                    if module['kind'] == 'curves':
                        effective_diagnostic['output_histograms'] = input_histograms(mixed)
                    record = dict(record,output=mixed,state=mixed_state,diagnostic=effective_diagnostic)
                except ValueError as exc:
                    if not allow_partial:
                        raise
                    return dict(base=base,output=ingress,stages=stages,states=states,
                                output_state=current_state,notes=notes,diagnostics=diagnostics,
                                processing_error='Universal mask: '+str(exc),
                                last_valid=modules[index-1]['id'] if index else 'INPUT',
                                native_shape=native_shape,geometries=geometries,offsets=offsets,offset=offset)
            current=record['output'];current_state=record['state'];stages[module['id']]=current;states[module['id']]=current_state
            if not module['bypass']:
                bundle=record.get('gas_bundle') if not masked else None
                if bundle is not None:
                    gas_outputs[module['id']]=bundle
                handoff=bundle if module['kind']=='multichannel_stretch' else None
            if module['kind']=='separate_stars' and not module['bypass'] and module['settings'].crop_only:
                crop = module['settings'].crop
                if crop is not None:
                    x,y,right,bottom = crop
                    native_shape=(bottom-y,right-x)+native_shape[2:]
                    offset=(offset[0]+x,offset[1]+y)
            if pair is not None:
                native_shape=pair.images[0].shape
                offset=pair.offset
            if syqon_result is not None:
                native_shape=syqon_result.image.shape;offset=syqon_result.offset
            if module['kind'] == 'recombine_stars':
                native_shape = native_shape[:2] + current.shape[2:]
            geometries[module['id']]=native_shape
            offsets[module['id']]=offset
            if record['note']:notes.append(record['note'])
            if module['kind'] in ('stretch','statistical','parametric','filament','filament_wavelet','palette','palette_native','multichannel_stretch','curves','recombine_stars','masks','background_neutralization','colors'):
                diagnostics[module['id']]=dict(record.get('diagnostic',{}),result_cached=result_cached)
                if result_cached:diagnostics[module['id']]['elapsed']=0.
            if module['kind']=='compressor':
                diag=dict(record.get('diagnostic',{}))
                if module.get('spectrum',False) and not module['bypass']:
                    a,factor=dynamics_analysis.downsample(ingress,1024);b,_=dynamics_analysis.downsample(current,1024)
                    native_scale=float(np.sqrt((ingress_shape[0]/ingress.shape[0])*(ingress_shape[1]/ingress.shape[1])))
                    frequency,original=dynamics_analysis.spectrum(a,native_scale*factor);_,processed=dynamics_analysis.spectrum(b,native_scale*factor)
                    diag['spectrum']=(frequency,original,processed)
                diagnostics[module['id']]=diag
            # Bounded retained results; displayed stage references live in the UI until replaced.
            new.append(raw_record)
            effective_key = mixed_key if masked and not raw_record.get('universal_precomposited') else key
            previous_key=key[0] if module['kind']=='masks' else effective_key
        active_masks = {m['id'] for m in modules if m['kind']=='masks'}
        for mask_id in set(self.mask_documents)-active_masks:
            self.mask_documents.pop(mask_id, None)
        while self.mask_documents and buffer_bytes((new,self.mask_documents)) > self.cache_budget:
            self.mask_documents.popitem(last=False)
        for cache in (self.universal_blend_cache, self.universal_raw_cache):
            while cache and buffer_bytes((new,self.universal_raw_cache,self.universal_blend_cache)) > self.cache_budget:
                cache.popitem(last=False)
        # Keep compact stage outputs before expensive disposable analyses.
        while self.filament_cache and buffer_bytes((new,self.filament_cache))>self.cache_budget:
            self.filament_cache.popitem(last=False)
        for i in sorted((i for i in range(len(new)) if new[i] is not None),key=lambda i:buffer_bytes(new[i].get('engine',{})),reverse=True):
            if buffer_bytes((new,self.filament_cache))<=self.cache_budget:break
            new[i]=dict(new[i],engine={})
        # Preserve positions when a stage cannot fit: later cached stages still remain usable.
        candidates=sorted((i for i in range(len(new)) if new[i] is not None),key=lambda i:(new[i]['key'][2]=='filament',-new[i]['output'].nbytes))
        for i in candidates:
            if buffer_bytes((new,self.filament_cache))<=self.cache_budget:break
            new[i]=None
        while new and new[-1] is None:new.pop()
        self.serial_cache=new
        self.serial_caches_by_divisor[divisor] = new
        self.serial_caches_by_divisor.move_to_end(divisor)
        while len(self.serial_caches_by_divisor) > 1 and buffer_bytes(self.serial_caches_by_divisor) > self.cache_budget:
            self.serial_caches_by_divisor.popitem(last=False)
        if cancel.is_set():raise Cancelled()
        sky_display=any(m['kind']=='palette' and not m['bypass'] and (sky_active(m['settings']) or any(any(x!=y for x,y in c['points']) for c in m['settings'].values()['gas_curves']['channels'].values())) for m in modules[(checkpoint+1) if checkpoint is not None else 0:])
        if checkpoint is not None:sky_display=sky_display or modules[checkpoint]['settings'].direct_display
        return dict(gas_outputs=gas_outputs if divisor==1 else {}, native_shape=native_shape, geometries=geometries, offsets=offsets, offset=offset, freeze_index=checkpoint,base=base,output=current,stages=stages,states=states,output_state=current_state,notes=notes,diagnostics=diagnostics,sky_direct_display=sky_display,
                    sky_proxy_preview=bool(sky_display and divisor!=1))

    def serial_project(self, snapshot, *, include_mask_pixels=True):
        from .stretch import settings_record as stretch_settings_record
        sequential=snapshot['modules']
        providers={}
        for index,module in enumerate(sequential):
            if module['kind']=='palette_native' and not module['bypass']:
                source=multichannel.predecessor(sequential,index)
                if source is not None:
                    providers[module['id']]=source
        snapshot=dict(snapshot,modules=snapshot.get("graph_modules",snapshot["modules"]))
        data=dict(schema=2,application='AstroChain Prototype',source=dict(sha256=self.fingerprint),versions=dict(ghs='0.4.1',spatial='0.1.2'),input=dict(state_index=snapshot['state_index'],ghs=asdict(snapshot['ghs']),integrated=snapshot['integrated']),modules=[dict(id=m['id'],kind=m['kind'],settings=({'crop':m['settings'].crop,'crop_only':m['settings'].crop_only, 'engine':m['settings'].engine} if m['kind']=='separate_stars' else stretch_settings_record(m['settings'], include_mask_pixels=include_mask_pixels) if m['kind']=='stretch' else m['settings'].to_project(include_mask_pixels) if m['kind']=='masks' else asdict(m['settings'])),bypass=m['bypass'],force=m.get('force',False),position=m.get('position')) for m in snapshot['modules']],preview_divisor=snapshot['divisor'],output=dict(format=snapshot['format'],path=snapshot['path']))
        if any(m['kind'] == 'background_neutralization' for m in snapshot['modules']):
            data['versions']['background_neutralization'] = BACKGROUND_VERSION
        if any(m['kind']=='masks' for m in snapshot['modules']):data['versions']['masks']=MASKS_VERSION
        if any(m['kind']=='palette_native' for m in snapshot['modules']):data['versions']['palette_native']=NATIVE_PALETTE_VERSION
        if any(m['kind']=='multichannel_stretch' for m in snapshot['modules']):
            data['versions']['multichannel_stretch']=multichannel.VERSION
        for record in data['modules']:
            if record['kind']=='palette_native':
                source=record['settings'].get('gas_from') or providers.get(record['id'])
                if source:
                    record['settings']['gas_from']=source
                else:
                    record['settings'].pop('gas_from',None)
        if any((m['settings'].extraction_method if m['kind']=='palette_native' else m['settings'].values()['extraction_method'] if m['kind']=='palette' else 'matrix')==spectral.METHOD for m in snapshot['modules']):data['versions']['spectral_extraction']=spectral.VERSION
        if any((m['settings'].extraction_method if m['kind']=='palette_native' else m['settings'].values()['extraction_method'] if m['kind']=='palette' else 'matrix')==response_profiles.METHOD for m in snapshot['modules']):data['versions']['response_profiles']=response_profiles.VERSION
        for module in data['modules']:
            if module['kind'] == 'recombine_stars' and not module['settings']['saturation']:
                module['settings'].pop('saturation')
            if module['kind'] == 'separate_stars':
                if module['settings']['engine'] == 'starnet':
                    module['settings'].pop('engine')
                    data['versions'].setdefault('separate_stars', STAR_VERSIONS[0])
                else:
                    data['versions']['separate_stars'] = STAR_VERSION
        if any(m['kind']=='recombine_stars' for m in snapshot['modules']):data['versions']['recombine_stars']=RECOMBINE_VERSION
        if any(m['kind']=='syqon' for m in snapshot['modules']):data['versions']['syqon']=SYQON_VERSION
        if any(m['kind']=='freeze' for m in snapshot['modules']):data['versions']['freeze']=FREEZE_VERSION
        data['output']['exports']=dict(snapshot.get('exports',dict(components=False,rgb=False,palette_source=None)))
        if any(m['kind']=='palette' for m in snapshot['modules']):data['versions']['palette']='9.7-nebula-0.6.8'
        if any(m['kind']=='palette' and sky_active(m['settings']) for m in snapshot['modules']):data['versions']['sky']=SKY_VERSION
        if any(m['kind']=='palette' and is_foraxx(m['settings'].values()['view_a']) for m in snapshot['modules']):data['versions']['foraxx']=FORAXX_VERSION
        if any(m['kind']=='statistical' or (m['kind']=='palette_native' and 'statistical' in m['settings'].gas_stretch_methods) for m in snapshot['modules']):data['versions']['statistical']=STATISTICAL_VERSION
        if any(m['kind']=='stretch' for m in snapshot['modules']):
            data['versions'].update(stretch=STRETCH_VERSION, statistical=STATISTICAL_VERSION)
        if any(m['kind']=='hdr_fusion' for m in snapshot['modules']):data['versions']['hdr_fusion']=HDR_FUSION_VERSION
        if any(m['kind']=='clahe' for m in snapshot['modules']):data['versions']['clahe']=CLAHE_VERSION
        if any(m['kind']=='curves' for m in snapshot['modules']):data['versions']['curves']=CURVES_VERSION
        if any(m['kind']=='colors' for m in snapshot['modules']):
            data['versions']['colors']='12.5' if any(m['kind']=='colors' and 'chromatic' in m['settings'].values() for m in snapshot['modules']) else '12.4'
        if any(m['kind']=='filament_wavelet' for m in snapshot['modules']):data['versions']['filament_wavelet']=filament_wavelet.VERSION
        if any(m['kind']=='filament' for m in snapshot['modules']):data['versions']['filament']='0.6.0-trial-b6'
        if any(m['kind']=='parametric' for m in snapshot['modules']):data['versions']['parametric']='0.2.2'
        if any(m['kind']=='compressor' for m in snapshot['modules']):data['versions']['compressor']='0.2.2'
        for source,target in zip(snapshot['modules'],data['modules']):
            if source['kind']=='compressor':target.update(auto_reference=source.get('auto_reference',True),spectrum=source.get('spectrum',False))
        native_inputs={m['id']:native_input_signature(m['settings'],self.channel_frames) for m in snapshot['modules'] if m['kind'] in ('palette_native','multichannel_stretch') and m['settings'].source=='fits_channels'
                       and m['id'] not in providers and not getattr(m['settings'],'gas_from','')}
        if native_inputs:data['native_palette_inputs']=native_inputs
        data['wiring_version']=2
        data['connections']=snapshot.get('connections',[])
        data['endpoints']=snapshot.get('endpoints',{})
        data['display']=dict(enabled=snapshot.get('display_auto',True),settings=asdict(self.display_settings),engine='ghs',version='0.4.1')
        return data

    def load_serial_project(self, data):
        if data.get('schema')==1:
            gs,eq=self.validate_project(data)
            import uuid
            return dict(state_index=data['input']['state_index'],ghs=gs,integrated=True,modules=[dict(id=str(uuid.uuid4()),kind='eq',settings=eq,bypass=data['module']['bypass'],force=False)],divisor=data['preview_divisor'],format='Host document' if data['output']['format']=='Documento AstroSuite' else data['output']['format'],path=data['output']['path'])
        if data.get('schema')!=2 or data.get('application')!='AstroChain Prototype':raise ValueError('Unsupported project')
        if data['source']['sha256']!=self.fingerprint:raise ValueError('Select the same original image as the project.')
        supported=dict(background_neutralization=BACKGROUND_VERSION,syqon=SYQON_VERSION,hdr_fusion=HDR_FUSION_VERSION,masks=MASKS_VERSION,recombine_stars=RECOMBINE_VERSION,separate_stars=STAR_VERSION,stretch=STRETCH_VERSION,statistical=STATISTICAL_VERSION,clahe=CLAHE_VERSION,palette_native=NATIVE_PALETTE_VERSION,freeze=FREEZE_VERSION,curves=CURVES_VERSION,ghs='0.4.1',spatial='0.1.2',compressor='0.2.2',parametric='0.2.2',filament_wavelet=filament_wavelet.VERSION,filament='0.6.0-trial-b6',palette='9.7-nebula-0.6.8',colors='12.4',foraxx=FORAXX_VERSION,sky=SKY_VERSION)
        def version_supported(kind,version):
            if kind=='colors':return version in ('12.4','12.5')
            if kind=='multichannel_stretch':return version==multichannel.VERSION
            if kind=='filament_wavelet':return version in filament_wavelet.COMPATIBLE_VERSIONS
            if kind == 'background_neutralization':return version in ('0.1.0', BACKGROUND_VERSION)
            if kind=='masks':return version in MASKS_COMPATIBLE_VERSIONS
            if kind=='response_profiles':return version==response_profiles.VERSION
            if kind=='spectral_extraction':return version==spectral.VERSION
            if kind=='recombine_stars':return version in RECOMBINE_VERSIONS
            if kind=='separate_stars':return version in STAR_VERSIONS
            if kind=='stretch':return version in STRETCH_COMPATIBLE_VERSIONS
            if kind=='curves':return version in ('0.1.0',CURVES_VERSION)
            if kind=='palette_native':return version in NATIVE_PALETTE_COMPATIBLE_VERSIONS
            return supported.get(kind)==version
        if not isinstance(data['versions'],dict) or any(not version_supported(k,v) for k,v in data['versions'].items()) or any(data['versions'].get(k)!=supported[k] for k in ('ghs','spatial')):raise ValueError('Incompatible engine versions')
        def parse(kind,values):
            p=dict(values)
            if kind=='ghs':
                p['output_points']=tuple(tuple(x) for x in p['output_points']);settings=ghs.Settings(**p);ghs.check(settings);return settings
            if kind=='palette_native':
                if p.get('protect') and p.get('sky_roi'):
                    p.setdefault('sky_method', 'offset')
                return NativePaletteSettings(**p)
            if kind=='multichannel_stretch':return multichannel.Settings(**p)
            if kind=='recombine_stars':return RecombineSettings(**p)
            if kind=='syqon':return SyqonSettings(**dict(p,token=''))
            if kind=='separate_stars':return StarSettings(crop=p.get('crop'),crop_only=p.get('crop_only',False),engine=p.get('engine','starnet'))
            if kind=='masks':return MaskNodeSettings.from_project(p)
            if kind=='freeze':return FreezeSettings(**p)
            if kind=='stretch':return StretchSettings.from_project(p,parse)
            if kind == 'background_neutralization':
                return BackgroundSettings(**({'method': 'protected', **p} if data['versions'].get('background_neutralization') == '0.1.0' else p))
            if kind=='statistical':return StatisticalSettings(**p)
            if kind=='hdr_fusion':
                if 'linked' in p:
                    linked = p.pop('linked')
                    if type(linked) is not bool or 'channel_blend' in p:
                        raise ValueError('Invalid HDR Fusion channel mode')
                    p['channel_blend'] = 0.0 if linked else 1.0
                return HDRFusionSettings(**p)
            if kind=='clahe':return ClaheSettings(**p)
            if kind=='curves':return CurveSettings(**p)
            if kind=='eq':p['gains']=tuple(p['gains']);return EqualizerSettings(**p)
            if kind=='palette':return PaletteSettings(**p)
            if kind=='colors':return ColorSettings(**p)
            if kind=='filament_wavelet':return filament_wavelet.WaveletSettings(**p)
            if kind=='filament':return FilamentSettings(**p)
            if kind=='parametric':
                p['bands']=tuple(ParametricBand(**b) for b in p['bands']);return ParametricSettings(**p)
            if kind=='compressor':
                p['local']=dynamics.Band(**p['local']);p['bands']=tuple(dynamics.Band(**b) for b in p['bands']);p['crossovers']=tuple(p['crossovers'])
                settings=dynamics.Settings(**p);settings.validate()
                if settings.spatial_response>256 or any(not -24<=b.threshold<=4 for b in (*settings.bands,settings.local)) or settings.crossovers[-1]>1e6 or np.min(np.diff(settings.crossovers))<.1:raise ValueError('Compressor parameters outside the control ranges')
                return settings
            raise ValueError('Unknown module')
        state=data['input']['state_index'];divisor=data['preview_divisor'];integrated=data['input']['integrated']
        if type(state) is not int or state not in (0,1,2) or divisor not in (1,2,4,8) or type(integrated) is not bool:raise ValueError('Invalid INPUT')
        modules=[];ids=set()
        for m in data['modules']:
            if not isinstance(m['id'],str) or not m['id'] or m['id'] in ids:raise ValueError('Invalid instance identifier')
            if type(m['bypass']) is not bool or type(m.get('force',False)) is not bool:raise ValueError('Invalid module state')
            if m['kind']=='multichannel_stretch' and data['versions'].get('multichannel_stretch')!=multichannel.VERSION:
                raise ValueError('Incompatible Multichannel Stretch version')
            if m['kind']=='masks' and data['versions'].get('masks') not in MASKS_COMPATIBLE_VERSIONS:raise ValueError('Incompatible Masks version')
            if m['kind']=='compressor' and (data['versions'].get('compressor')!='0.2.2' or type(m.get('auto_reference',True)) is not bool or type(m.get('spectrum',False)) is not bool):raise ValueError('Invalid compressor or missing version')
            if m['kind']=='palette_native' and data['versions'].get('palette_native') not in NATIVE_PALETTE_COMPATIBLE_VERSIONS:raise ValueError('Incompatible Palette Studio version')
            if m['kind'] == 'background_neutralization' and data['versions'].get('background_neutralization') not in ('0.1.0', BACKGROUND_VERSION):
                raise ValueError('Incompatible Background Neutralization version')
            if m['kind']=='statistical' and data['versions'].get('statistical')!=STATISTICAL_VERSION:raise ValueError('Incompatible Statistical Stretch version')
            if m['kind']=='stretch' and (data['versions'].get('stretch') not in STRETCH_COMPATIBLE_VERSIONS or data['versions'].get('statistical')!=STATISTICAL_VERSION):
                raise ValueError('Incompatible Stretch version')
            if m['kind']=='recombine_stars' and data['versions'].get('recombine_stars') not in RECOMBINE_VERSIONS:raise ValueError('Incompatible Recombine Stars version')
            if m['kind']=='syqon' and data['versions'].get('syqon')!=SYQON_VERSION:raise ValueError('Incompatible SyQon module version')
            if m['kind']=='hdr_fusion' and data['versions'].get('hdr_fusion')!=HDR_FUSION_VERSION:raise ValueError('Incompatible HDR Fusion version')
            if m['kind']=='clahe' and data['versions'].get('clahe')!=CLAHE_VERSION:raise ValueError('Incompatible CLAHE version')
            if m['kind']=='freeze' and data['versions'].get('freeze')!=FREEZE_VERSION:raise ValueError('Incompatible Freeze version')
            if m['kind']=='curves' and data['versions'].get('curves') not in ('0.1.0',CURVES_VERSION):raise ValueError('Incompatible Curves version')
            if m['kind']=='parametric' and data['versions'].get('parametric')!='0.2.2':raise ValueError('Incompatible Parametric Equalizer version')
            if m['kind']=='filament_wavelet' and data['versions'].get('filament_wavelet') not in filament_wavelet.COMPATIBLE_VERSIONS:raise ValueError('Incompatible Filament Enhancer version')
            if m['kind']=='filament' and data['versions'].get('filament')!='0.6.0-trial-b6':raise ValueError('Incompatible Nebula Filament version')
            if m['kind']=='palette' and data['versions'].get('palette')!=supported['palette']:raise ValueError('Incompatible Nebula Palette version')
            if m['kind']=='colors' and data['versions'].get('colors') not in ('12.4','12.5'):raise ValueError('Incompatible Nebula Colors version')
            ids.add(m['id']);node=dict(m);node['settings']=parse(m['kind'],m['settings'])
            if m['kind']=='palette_native' and 'statistical' in node['settings'].gas_stretch_methods and data['versions'].get('statistical')!=STATISTICAL_VERSION:raise ValueError('Incompatible gas Statistical Stretch version')
            if ((node['settings'].extraction_method if m['kind']=='palette_native' else node['settings'].values()['extraction_method'] if m['kind']=='palette' else 'matrix')==spectral.METHOD and data['versions'].get('spectral_extraction')!=spectral.VERSION):raise ValueError('Incompatible experimental extraction version')
            if ((node['settings'].extraction_method if m['kind']=='palette_native' else node['settings'].values()['extraction_method'] if m['kind']=='palette' else 'matrix')==response_profiles.METHOD and data['versions'].get('response_profiles')!=response_profiles.VERSION):raise ValueError('Incompatible response profile engine version')
            if m['kind']=='palette' and sky_active(node['settings']) and data['versions'].get('sky')!=SKY_VERSION:raise ValueError('Incompatible sky neutralization version')
            if m['kind']=='palette' and is_foraxx(node['settings'].values()['view_a']) and data['versions'].get('foraxx')!=FORAXX_VERSION:raise ValueError('Incompatible Foraxx version')
            if m['kind'] in ('palette_native','multichannel_stretch') and node['settings'].source=='fits_channels' and not getattr(node['settings'],'gas_from',''):
                expected=data.get('native_palette_inputs',{}).get(m['id'])
                if expected is None or tuple(map(tuple,expected))!=native_input_signature(node['settings'],self.channel_frames):raise ValueError('Palette Studio channel inputs changed or are missing; restore the files or reassign the channels')
            pos=m.get('position')
            if pos is not None and (not isinstance(pos,list) or len(pos)!=2 or not all(isinstance(x,(int,float)) and np.isfinite(x) for x in pos)):raise ValueError('Invalid position')
            modules.append(node)
        if data['output']['format'] not in ('Host document','Documento AstroSuite','FITS float32','FITS float64') or not isinstance(data['output']['path'],str):raise ValueError('Invalid OUTPUT')
        exports=data['output'].get('exports',dict(components=False,rgb=False,palette_source=None))
        if not isinstance(exports,dict) or set(exports)!={'components','rgb','palette_source'} or type(exports['components']) is not bool or type(exports['rgb']) is not bool or (exports['palette_source'] is not None and not isinstance(exports['palette_source'],str)):raise ValueError('Invalid OUTPUT exports')
        if exports['components'] and not any(m['id']==exports['palette_source'] and m['kind'] in multichannel.EXPORT_KINDS and not m['bypass'] for m in modules):raise ValueError('Palette node unavailable for channel export')
        chain=['input']+[m['id'] for m in modules]+['output'];expected=list(zip(chain,chain[1:]))
        if data.get('wiring_version',1) not in (1,2):raise ValueError('Unsupported wiring version')
        connections=data.get('connections',expected) if data.get('wiring_version',1)==2 else data.get('connections') or expected
        from .wiring import ordered_ids
        ordered_ids([m['id'] for m in modules],connections,require_output=False)
        endpoints=data.get('endpoints',{})
        if not isinstance(endpoints,dict) or any(key not in ('input','output') or not isinstance(pos,list) or len(pos)!=2 or not all(isinstance(v,(int,float)) and np.isfinite(v) for v in pos) for key,pos in endpoints.items()):raise ValueError('Invalid INPUT/OUTPUT positions')
        display=data.get('display',{})
        if display and (type(display.get('enabled')) is not bool or display.get('engine')!='ghs' or display.get('version')!='0.4.1'):raise ValueError('Unsupported display configuration')
        return dict(exports=dict(exports),display_auto=display.get('enabled',True),display_settings=parse('ghs',display['settings']) if display else self.initial,endpoints=endpoints,connections=connections,state_index=state,ghs=parse('ghs',data['input']['ghs']),integrated=integrated,modules=modules,divisor=divisor,format='Host document' if data['output']['format']=='Documento AstroSuite' else data['output']['format'],path=data['output']['path'])

def identity_ghs(settings):
    return settings.strength==0 and settings.black==0 and settings.color==1 and settings.output_points==((0.,0.),(1.,1.))


def buffer_bytes(value,seen=None):
    seen=set() if seen is None else seen
    if id(value) in seen:return 0
    seen.add(id(value))
    if isinstance(value,np.ndarray):return value.nbytes
    if isinstance(value,MaskDocument):return buffer_bytes(value.__dict__,seen)
    if isinstance(value,PassPipeline):return value.cache_bytes+value.source.nbytes
    if isinstance(value,dict):return sum(buffer_bytes(v,seen) for v in value.values())
    if isinstance(value,(tuple,list)):return sum(buffer_bytes(v,seen) for v in value)
    return 0


def reduce_image(image,divisor):
    if divisor==1:return image
    h,w=image.shape[:2];target=(max(2,round(h/divisor)),max(2,round(w/divisor)))
    factors=(target[0]/h,target[1]/w)
    filtered=gaussian_filter(image,tuple(max(0,(1/f-1)/2) for f in factors)+((0,) if image.ndim==3 else ()),mode='reflect')
    return zoom(filtered,factors+((1,) if image.ndim==3 else ()),order=1,prefilter=False)
