"""Private native-resolution preview of the current node settings."""
from math import floor, ceil
import numpy as np
from PyQt6.QtCore import QRunnable
from .model import Pipeline, MODULE_NAMES, Cancelled
from .vendor.ghs import core as ghs


def validate_path(snapshot):
    if snapshot['state'] not in ('linear','nonlinear'):
        raise ValueError('Confirm the INPUT state.')


def bounds(shape, rect):
    h,w=shape[:2]
    a,b,c,d=rect
    x,y=max(0,floor(a*w)),max(0,floor(b*h))
    end,bottom=min(w,ceil(c*w)),min(h,ceil(d*h))
    if end-x<2 or bottom-y<2:raise ValueError('Drag a rectangle of at least 2 × 2 pixels.')
    return x,y,end,bottom


class RegionJob(QRunnable):
    def __init__(self, full, region, box, snapshot, clipping, cancel, events):
        super().__init__()
        self.full,self.region,self.box=full,region,box
        self.snapshot,self.clipping,self.cancel,self.events=snapshot,clipping,cancel,events

    def run(self):
        try:
            x,y,end,bottom=self.box
            region=self.region
            snap=self.snapshot
            modules=[]
            refs={}
            stamps=[]
            warnings=[]
            point=snap['preview_point']
            if point not in ('input','original'):
                for index,m in enumerate(snap['modules']):
                    modules.append(m.copy())
                    if not m['bypass'] and m['kind']=='syqon':
                        from .syqon import STUDIO
                        if m['settings'].model==STUDIO:
                            raise ValueError('SyQon Studio · manual result requires the full image.')
                    needs_ref=m['kind'] in ('background_neutralization','multichannel_stretch','statistical','ghs') or (m['kind']=='compressor' and m.get('auto_reference',True))
                    if m['kind']=='palette_native':
                        settings=m['settings']
                        needs_ref=(settings.palette.startswith('Foraxx') or bool(settings.protect and settings.sky_roi)
                                   or 'statistical' in settings.gas_stretch_methods)
                    if m['kind']=='colors' and not m['bypass']:
                        from .color_runtime import native_range
                        key=self.full.reference_key(snap['state'],snap['ghs'],snap['integrated'],modules[:-1],m)
                        cached=self.full.stage_references.get(m['id'])
                        if not cached or cached[0]!=key:
                            native=self.full.compute_serial(snap['state'],snap['ghs'],snap['integrated'],
                                modules[:-1],1,self.cancel,lambda _message:None)['output']
                            cached=(key,native_range(native))
                            self.full.stage_references[m['id']]=cached
                        refs[m['id']]=cached[1]
                        stamps.append((m['id'],id(cached[1])))
                    if not m['bypass'] and needs_ref:
                        key=self.full.reference_key(snap['state'],snap['ghs'],snap['integrated'],modules[:-1],m)
                        cached=self.full.stage_references.get(m['id'])
                        if cached and cached[0]==key:
                            refs[m['id']]=cached[1]
                            stamps.append((m['id'],id(cached[1])))
                            if m['kind']=='background_neutralization' and 'background' not in cached[1]:
                                warnings.append(MODULE_NAMES[m['kind']]+' · '+cached[1].get('message','Full sky unavailable.'))
                            if m['kind']=='multichannel_stretch' and cached[1].sky is None:
                                warnings.append(MODULE_NAMES[m['kind']]+' · '+cached[1].message)
                        else:
                            warnings.append(MODULE_NAMES[m['kind']]+' · full reference unavailable')
                    if not m['bypass'] and m['kind'] in ('filament','filament_wavelet','hdr_fusion','stretch','masks','clahe','recombine_stars'):
                        warnings.append(MODULE_NAMES[m['kind']]+' · regional analysis')
                    if m['id']==point:break
            if region is None or region.roi_stamps!=stamps:
                region=Pipeline(self.full.source[y:bottom,x:end],self.full.metadata)
                region.roi_special={}
                region.roi_stamps=stamps
                region.roi_box=self.box
                region.roi_full_shape=self.full.source.shape[:2]
            region.roi_references=refs
            from lumerys_shared_masks.chain_state import Geometry,project_corrections
            from dataclasses import replace
            fx,fy=0,0
            fh,fw=self.full.source.shape[:2]
            rx,ry,rr,rb=self.box
            for m in modules:
                if m['bypass']:continue
                settings=m['settings']
                local=(rx-fx,ry-fy,rr-fx,rb-fy)
                if m['kind']=='masks' and settings.corrections:
                    parent=Geometry((fh,fw),(fx,fy),self.full.fingerprint)
                    dest=Geometry((rb-ry,rr-rx),(rx-x,ry-y),region.fingerprint)
                    m['settings']=project_corrections(settings,parent,local,dest)
                if m['kind']=='recombine_stars':
                    m['roi_stellar_grid']=((fh,fw),local)
                    if m.get('stellar_frame') is not None:
                        name,frame=m['stellar_frame']
                        if frame.shape[:2]!=(fh,fw):
                            raise ValueError('Recombine Stars · registered stellar geometry differs.')
                        l,t,r,b=local
                        m['stellar_frame']=(name,frame[t:b,l:r])
                if m['kind']=='separate_stars' and settings.crop:
                    l,t,r,b=settings.crop
                    if r>fw or b>fh:raise ValueError('Separate Stars · crop exceeds full-stage geometry.')
                    fx,fy,fw,fh=fx+l,fy+t,r-l,b-t
                    nx,ny=max(rx,fx),max(ry,fy)
                    rr,rb=min(rr,fx+fw),min(rb,fy+fh)
                    if rr<=nx or rb<=ny:
                        raise ValueError('Separate Stars · ROI lies outside the node crop.')
                    m['settings']=replace(settings,crop=(nx-rx,ny-ry,rr-rx,rb-ry))
                    rx,ry=nx,ny
            from .recalculate import rebuild
            _,_,result=rebuild(self.full,dict(snap,modules=modules),snap.get('backends',{}),
                               self.cancel,lambda message:None,region=region)
            raw=result['output']
            pick_data=None
            origin=result['offset']
            if snap.get('color_pick'):
                from .color_runtime import pick_reference
                raw,state,_,origin=pick_reference(result,modules,snap['color_pick'],refs.get(snap['color_pick']))
                pick_data=(raw,(x+origin[0],y+origin[1]))
            else:state=result['output_state']
            mapped=raw
            if snap['display_auto'] and state=='linear':
                settings=self.full.display_settings
                mapped=ghs.process(raw,ghs.build_curve(settings,self.full.analysis),settings)
            pixels=np.clip(mapped,0,1)
            if pixels.ndim==2:pixels=np.repeat(pixels[...,None],3,axis=-1)
            if self.clipping:
                rgb=mapped if mapped.ndim==3 else mapped[...,None]
                pixels[np.any(rgb<0,axis=-1)]=(0,1,1)
                pixels[np.any(rgb>1,axis=-1)]=(1,1,0)
            data=dict(region=region,offset=origin,color_pick=pick_data,pixels=np.ascontiguousarray(np.rint(pixels*255),dtype=np.uint8),
                      warnings=warnings,diagnostics=result['diagnostics'])
        except Cancelled:
            data={}
        except Exception as exc:
            data=dict(error=str(exc) or type(exc).__name__)
        self.events.done.emit(data)
