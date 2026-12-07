import threading
from types import SimpleNamespace
from dataclasses import replace
import numpy as np
from lumerys_core import freeze,model
from lumerys_core.background_neutralization import BackgroundSettings
from lumerys_core.multichannel_stretch import Settings
from lumerys_core.palette_native import NativePaletteSettings
from lumerys_core.roi_preview import RegionJob
from lumerys_core.recalculate import rebuild


def test_existing_graph_and_restored_full():
    rng=np.random.default_rng(32)
    a=rng.normal(.018,.00025,(512,768,3)).astype('f')
    a[...,0]+=.001
    box=300,210,428,338
    x,y,r,b=box
    a[y:b,x:r]+=.04
    p=model.Pipeline(a)
    def node(kind,settings):
        return dict(id=kind,kind=kind,bypass=False,settings=settings)
    nodes=[node('background_neutralization',BackgroundSettings(method='protected',roi=(.1,.1,.2,.2))),
           node('multichannel_stretch',Settings()),node('palette_native',NativePaletteSettings()),
           node('freeze',freeze.FreezeSettings()),node('filament',model.FilamentSettings())]
    snap=dict(state='linear',ghs=p.initial,integrated=False,modules=nodes,preview_point='output',display_auto=False)
    cancel=threading.Event()
    p,updates,baseline=rebuild(p,snap,{},cancel,lambda _:None)
    nodes[3]['settings']=updates['freeze']
    data={}
    events=SimpleNamespace(done=SimpleNamespace(emit=data.update))
    RegionJob(p,None,box,snap,False,cancel,events).run()
    assert 'error' not in data,data
    reg=data['region']
    assert not any('unavailable' in w for w in data['warnings'])
    manual=model.Pipeline(a[y:b,x:r].copy())
    manual.roi_references=dict(reg.roi_references)
    manual.roi_special={}
    _,_,expected=rebuild(manual,snap,{},cancel,lambda _:None,region=manual)
    np.testing.assert_array_equal(reg.serial_cache[-1]['output'],expected['output'])
    assert set(reg.freeze_frames).isdisjoint(p.freeze_frames)
    np.testing.assert_array_equal(rebuild(p,snap,{},cancel,lambda _:None)[2]['output'],baseline['output'])
    nodes[0]['settings']=replace(nodes[0]['settings'],strength=.42)
    RegionJob(p,reg,box,snap,False,cancel,events).run()
    assert any('Multichannel' in s for s in data['warnings'])


def test_stellar_pair_and_crop_offsets(monkeypatch):
    from lumerys_core.star_node import StarSettings
    from lumerys_core import star_separation
    a=np.random.default_rng(7).random((80,100,3),dtype='f')
    def separate(image,crop,engine,cancel,progress,state):
        if crop:
            x,y,r,b=crop
            image=image[y:b,x:r]
        return image*.75,image*.25
    monkeypatch.setattr(star_separation,'separate_axiom',separate)
    p=model.Pipeline(a)
    m=dict(id='s',kind='separate_stars',settings=StarSettings(crop=(25,12,75,65),engine='axiom-mini'),bypass=False)
    snap=dict(state='linear',ghs=p.initial,integrated=False,modules=[m],preview_point='output',display_auto=False)
    cancel=threading.Event()
    p,updated,_=rebuild(p,snap,{},cancel,lambda _:None)
    m['settings']=updated['s']
    data={}
    RegionJob(p,None,(15,15,60,45),snap,False,cancel,SimpleNamespace(done=SimpleNamespace(emit=data.update))).run()
    assert 'error' not in data,data
    pair=data['region'].star_pairs['s']
    assert data['offset']==(10,0)
    assert pair.token!=p.star_pairs['s'].token
    np.testing.assert_array_equal(pair.images[0],a[15:45,25:60]*.75)
    np.testing.assert_array_equal(pair.images[1],a[15:45,25:60]*.25)
