"""Explicit-run bridge: precision, stale results, cancellation and UI handoff."""
from dataclasses import replace
from pathlib import Path
import json,os,sys,threading,time
import numpy as np
import pytest
from lumerys_core.syqon import SyqonSettings,SyqonResult,run,command
from lumerys_core.model import Pipeline,Cancelled
from lumerys_core.freeze import signature

@pytest.fixture
def cli(tmp_path):
    script=tmp_path/'fake syqon'
    script.write_text('#!'+sys.executable+'\n'+'''import sys,os,time
from pathlib import Path
from astropy.io import fits
mode=os.environ.get('SYQON_TEST_MODE','ok')
if mode=='sleep':
 print('test 10%',file=sys.stderr,flush=True);time.sleep(30)
if mode=='cancel':sys.exit(20)
if mode=='error':
 print('entitlement denied',file=sys.stderr);sys.exit(4)
a=sys.argv[1:];source,dest=map(Path,a[-2:])
with fits.open(source,memmap=False) as h:data=h[0].data.copy()
if mode=='shape':data=data[..., :-1]
if mode=='nan':data[...] = float('nan')
else:data=data*.5
hdu=fits.PrimaryHDU(data)
if mode in ('native','wrong-domain','wrong-order'):
 hdu.header['SYQSTATE']='NON_LINEAR' if mode=='wrong-domain' else 'LINEAR'
 hdu.header['HIERARCH SYQON_TRANSFER_FUNCTION']=hdu.header['SYQSTATE']
 hdu.header['SYQFLOAT']='NATIVE'
 hdu.header['ROWORDER']='BOTTOM-UP' if mode=='wrong-order' else 'TOP-DOWN'
if '--gui' in a or '--stars-output' in a:
 assert '--domain' in a and '--precision' in a
 if '--gui' in a:assert '--model' not in a
 hdu.header['SYQSTATE']='LINEAR'
 hdu.header['ROWORDER']='TOP-DOWN'
 stars=fits.PrimaryHDU(data*.25)
 stars.header['HIERARCH SYQON_STAR_LAYER_FORMAT']='SCREEN'
 stars.writeto(Path(a[a.index('--stars-output')+1]) if '--stars-output' in a else Path(os.environ.get('SYQON_TEST_GUI_STARS_FOLDER',str(source.parent)))/f'syqon_{source.stem}_stars.fits')
hdu.writeto(dest)
print('[test diagnostics on stdout]')
print(dest.resolve())
''');script.chmod(0o755);return script

@pytest.fixture
def image():
    return np.linspace(.001,.5,48*64*3,dtype=np.float32).reshape(48,64,3)

@pytest.mark.parametrize('mono,precision',[(False,np.float32),(True,np.float64)])
def test_real_process_fits_roundtrip(cli,image,mono,precision):
    source=np.array(image[...,0] if mono else image,dtype=precision);original=source.copy()
    result=run(source,SyqonSettings(),'linear',cli,threading.Event())
    np.testing.assert_array_equal(result,source*.5);np.testing.assert_array_equal(source,original)
    assert result.dtype==source.dtype and not result.flags.writeable

@pytest.mark.parametrize('mode,match',[('error','Sign in'),('shape','geometry'),('nan','non-finite')])
def test_failed_outputs_never_accepted(cli,image,monkeypatch,mode,match):
    monkeypatch.setenv('SYQON_TEST_MODE',mode)
    with pytest.raises(ValueError,match=match):run(image,SyqonSettings(),'linear',cli,threading.Event())

@pytest.mark.parametrize('mode,match', [('ok', 'tonal domain'),
    ('wrong-domain', 'tonal domain'), ('wrong-order', 'row order'), ('error', 'Sign in')])
def test_axiom_rejects_invalid_native_roundtrip(cli,image,monkeypatch,mode,match):
    from lumerys_core.star_separation import separate_axiom
    monkeypatch.setenv('SYQON_CLI_PATH', str(cli))
    monkeypatch.setenv('SYQON_TEST_MODE', mode)
    with pytest.raises(ValueError, match=match):
        separate_axiom(image, None, 'axiom', threading.Event(), lambda _: None)

def test_cancellation_terminates_child(cli,image,monkeypatch):
    monkeypatch.setenv('SYQON_TEST_MODE','sleep');event=threading.Event();timer=threading.Timer(.3,event.set);timer.start()
    started=time.monotonic()
    try:
        with pytest.raises(Cancelled):run(image,SyqonSettings(),'linear',cli,event)
    finally:timer.cancel()
    assert time.monotonic()-started<7

def node(settings):return dict(id='syqon-test',kind='syqon',settings=settings,bypass=False,force=False)

def test_native_proxy_cache_and_stale_ingress(image):
    p=Pipeline(image);s=SyqonSettings();stamp=signature(p,'linear',p.initial,False,[])
    frame=SyqonResult.capture(image*.5,stamp,s,'linear',(0,0));p.syqon_results['syqon-test']=frame
    module=node(replace(s,token=frame.token))
    native=p.compute_serial('linear',p.initial,False,[module],1)['output']
    np.testing.assert_array_equal(native,image*.5)
    from lumerys_core.model import reduce_image
    proxy=p.compute_serial('linear',p.initial,False,[module],4)['output'];np.testing.assert_array_equal(proxy,reduce_image(native,4))
    changed=dict(module,settings=replace(module['settings'],application=.5))
    with pytest.raises(ValueError,match='Run is required'):p.compute_serial('linear',p.initial,False,[changed],1)
    from lumerys_core.curves import CurveSettings
    prior=dict(id='upstream',kind='curves',settings=CurveSettings(),bypass=False,force=False)
    with pytest.raises(ValueError,match='Run is required'):p.compute_serial('linear',p.initial,False,[prior,module],4)
    bypass=dict(changed,bypass=True);np.testing.assert_array_equal(p.compute_serial('linear',p.initial,False,[bypass],1)['output'],image)

def test_domain_and_parallax_arguments():
    with pytest.raises(ValueError,match='linear input'):command('cli',SyqonSettings(model='prism-essential'),'nonlinear',np.float32,'in','out')
    with pytest.raises(ValueError,match='one Parallax'):command('cli',SyqonSettings(correction=False),'linear',np.float32,'in','out')
    args=command('/app path/cli',SyqonSettings(model='parallax',reduction=True),'linear',np.float64,'in file','out file')
    assert args[0]=='/app path/cli' and '--family' in args and 'f64' in args and args[-2]=='in file'

def test_editor_async_completion_and_project_restore(cli,image):
    from PyQt6.QtWidgets import QApplication
    from lumerys_core.ui import ChainDialog
    app=QApplication.instance() or QApplication([])
    d=ChainDialog(image);d.state.setCurrentIndex(1);d.timer.stop()
    n=d.canvas.add_module('syqon');editor=d.editors[n.key];editor.cli.setText(str(cli));d.timer.stop()
    editor.start();deadline=time.monotonic()+15
    while editor.event is not None and time.monotonic()<deadline:
        app.processEvents();time.sleep(.02)
    assert editor.event is None and editor.settings().token,editor.status.text()
    d.timer.stop();snapshot=d.snapshot();result=d.pipeline.compute_serial('linear',d.pipeline.initial,False,snapshot['modules'],1)
    np.testing.assert_array_equal(result['output'],image*.5)
    project=d.pipeline.serial_project(snapshot);assert project['versions']['syqon']
    restored=d.pipeline.load_serial_project(json.loads(json.dumps(project)))
    assert restored['modules'][0]['settings'].token==''
    d.pipeline.compute_serial('linear',d.pipeline.initial,False,[dict(snapshot['modules'][0],bypass=True)],1)
    # Changed controls invalidate the native frame and cannot silently export old pixels.
    editor.application.setValue(50);assert not editor.settings().token and n.key not in d.pipeline.syqon_results
    d.timer.stop();d.close();app.processEvents()


def test_studio_result_and_cold_recalc_no_relaunch(cli,image,monkeypatch):
    from io import BytesIO
    from astropy.io import fits
    from lumerys_core import syqon,recalculate
    s=SyqonSettings(model=syqon.STUDIO)
    p=Pipeline(image)
    stamp=signature(p,'linear',p.initial,False,[])
    output=run(image,s,'linear',cli,threading.Event())
    np.testing.assert_array_equal(output.image,image*.5)
    assert output.state=='linear'
    with fits.open(BytesIO(output.stars_fits)) as h:
        assert h[0].header['SYQON_STAR_LAYER_FORMAT']=='SCREEN'
        np.testing.assert_array_equal(np.moveaxis(h[0].data,0,-1),image*.125)
    result=SyqonResult.capture(output,stamp,s,'linear',(0,0),native_input=image)
    p.syqon_results['syqon-test']=result
    m=node(replace(s,token=result.token))
    monkeypatch.setattr(syqon,'run',lambda *a,**kw:pytest.fail('Manual editor must not relaunch'))
    snap=dict(state='linear',ghs=p.initial,integrated=False,modules=[m])
    rebuilt,_,out=recalculate.rebuild(p,snap,{},threading.Event(),lambda _:None)
    np.testing.assert_array_equal(out['output'],output.image)
    assert rebuilt.syqon_results['syqon-test'].stars_fits==output.stars_fits
    from lumerys_core.curves import CurveSettings
    prior=dict(id='upstream',kind='curves',settings=CurveSettings(curves=(((0.,0.),(.25,.7),(1.,1.)),)+CurveSettings().curves[1:]),bypass=False,force=False)
    snap['modules'].insert(0,prior)
    with pytest.raises(ValueError,match='input changed'):
        recalculate.rebuild(p,snap,{},threading.Event(),lambda _:None)


def test_studio_editor_cancel_keeps_previous_image(cli,image,monkeypatch):
    from PyQt6.QtWidgets import QApplication
    from lumerys_core.syqon import STUDIO
    from lumerys_core.ui import ChainDialog
    app=QApplication.instance() or QApplication([])
    d=ChainDialog(image);d.state.setCurrentIndex(1);d.timer.stop()
    n=d.canvas.add_module('syqon');editor=d.editors[n.key];editor.cli.setText(str(cli))
    editor.model.setCurrentIndex(editor.model.findData(STUDIO));d.timer.stop()
    assert editor.run_button.text()=='Open SyQon Studio…'
    def finish():
        editor.start()
        deadline=time.monotonic()+15
        while editor.event is not None and time.monotonic()<deadline:
            app.processEvents();time.sleep(.02)
        assert editor.event is None
        d.timer.stop()
    finish()
    first=d.pipeline.syqon_results[n.key]
    assert first.stars_fits and editor.save_stars.isEnabled()
    monkeypatch.setenv('SYQON_TEST_MODE','cancel')
    finish()
    assert d.pipeline.syqon_results[n.key] is first
    assert editor.settings().token==first.token and 'unchanged' in editor.status.text()
    d.close();app.processEvents()


@pytest.mark.parametrize('operation,label',[('studio-editor','SyQon Studio'),('axiom-mini','SyQon Axiom')])
def test_studio_stars_recombine_inside_graph_and_from_fits(cli,image,tmp_path,operation,label):
    from lumerys_core import syqon,recalculate
    from lumerys_core.star_recombine import RecombineSettings
    from lumerys_core.curves import CurveSettings,process
    p=Pipeline(image); s=SyqonSettings(model=operation)
    stamp=signature(p,'linear',p.initial,False,[])
    output=run(image,s,'linear',cli,threading.Event(),collect_stars=True)
    result=SyqonResult.capture(output,stamp,s,'linear',(0,0),native_input=image)
    p.syqon_results['syqon-test']=result
    sep=node(replace(s,token=result.token))
    cfg=RecombineSettings()
    combo=dict(id='combined',kind='recombine_stars',settings=cfg,bypass=False,force=False)
    adjust=CurveSettings(curves=(((0.,0.),(.25,.39),(1.,1.)),)+CurveSettings().curves[1:])
    curve=dict(id='nebula-curves',kind='curves',settings=adjust,bypass=False,force=False)
    nodes=[sep,curve,combo]
    base=process(output.image,adjust)
    expected=base+(1-base)*result.stellar_pixels
    result_graph=p.compute_serial('linear',p.initial,False,nodes,1)
    np.testing.assert_allclose(result_graph['output'],expected,rtol=1e-6)
    assert result_graph['diagnostics']['combined']['stellar_source']==label
    assert result_graph['diagnostics']['combined']['blend']=='screen'
    rebuilt,_,full=recalculate.rebuild(p,dict(state='linear',ghs=p.initial,integrated=False,modules=nodes),
                                      {'syqon-test':str(cli)},threading.Event(),lambda _:None)
    np.testing.assert_array_equal(full['output'],result_graph['output'])
    path=tmp_path/'stars.fits';path.write_bytes(output.stars_fits)
    ext=dict(combo,settings=replace(cfg,path=str(path)))
    direct=Pipeline(output.image)
    imported=direct.compute_serial('linear',direct.initial,False,[curve,ext],1)
    np.testing.assert_allclose(imported['output'],expected,rtol=1e-6)
    p.syqon_results['syqon-test']=replace(result,stars_fits=None)
    p.serial_caches_by_divisor.clear()
    p.serial_cache=[]
    with pytest.raises(ValueError,match='Save star mask'):
        p.compute_serial('linear',p.initial,False,nodes,1)


def test_native_screen_preserves_ordinary_highlights_and_intensity():
    from lumerys_core.star_recombine import compose
    a=np.array([[.2,.65,.9,.95,1.05]],np.float32)
    b=np.array([[.25,.25,.95,1.,.6]],np.float32)
    np.testing.assert_allclose(compose(a,b,0,blend='screen'),a+np.clip(1-a,0,1)*b,rtol=1e-6)
    np.testing.assert_array_equal(compose(a,b,0,0,blend='screen'),a)
    np.testing.assert_allclose(compose(a,b,0,.4,blend='screen'),a+np.clip(1-a,0,1)*b*.4,rtol=1e-6)
    assert compose(a,b,0,3,blend='screen')[0,3]==1
    assert compose(a,b,0,blend='additive')[0,0] > compose(a,b,0,blend='screen')[0,0]


def test_studio_recovers_current_layer_in_remembered_folder(cli,image,tmp_path,monkeypatch):
    from lumerys_core import syqon
    folder=tmp_path/'Remembered SyQon masks';folder.mkdir()
    stale=folder/'syqon_input_stars_3.fits';stale.write_bytes(b'old run')
    view=iter((tmp_path,folder))
    monkeypatch.setattr(syqon,'studio_mask_folder',lambda:next(view))
    monkeypatch.setenv('SYQON_TEST_GUI_STARS_FOLDER',str(folder))
    result=run(image,SyqonSettings(model=syqon.STUDIO),'linear',cli,threading.Event())
    assert result.stars_fits and result.stars_fits!=stale.read_bytes()
    emitted=list(folder.glob('syqon_lumerys_*_stars.fits'))
    assert len(emitted)==1 and result.stars_fits==emitted[0].read_bytes()
    np.testing.assert_array_equal(result.image,image*.5)


@pytest.mark.parametrize('lo,hi', [(-.002, .67),(-.01, .995)])
def test_studio_signed_range_statistical_and_foraxx(lo,hi):
    from lumerys_core import syqon,recalculate
    from lumerys_core.palette_native import NativePaletteSettings
    from lumerys_core.statistical_stretch import StatisticalSettings
    src=np.random.default_rng(815).uniform(.01,.08,(48,56,3)).astype(np.float32)
    pixels=src.copy()
    pixels[0,0,(0,1)]=lo,hi
    settings=SyqonSettings(model=syqon.STUDIO)
    p=Pipeline(src)
    raw=syqon.SyqonOutput(pixels,'linear',b'unchanged stars sidecar')
    result=SyqonResult.capture(raw,signature(p,'linear',p.initial,False,[]),
                               settings,'linear',(0,0),native_input=src)
    p.syqon_results['syqon-test']=result
    sep=node(replace(settings,token=result.token))
    stats=dict(id='stat',kind='statistical',bypass=False,settings=StatisticalSettings())
    palette=dict(id='palette',kind='palette_native',bypass=False,settings=NativePaletteSettings(palette='Foraxx HOO'))
    graph=[sep,stats,palette]
    native=p.compute_serial('linear',p.initial,False,[sep],1)
    assert native['output_state']=='linear'
    assert native['output'].min()==0 and native['output'].max()<=1
    np.testing.assert_allclose(native['output'],(pixels-lo)/max(1.,hi-lo),rtol=3e-7,atol=1e-8)
    produced=p.compute_serial('linear',p.initial,False,graph,1)
    assert produced['output_state']=='nonlinear'
    assert not produced['diagnostics']['stat'].get('skipped')
    assert np.isfinite(produced['output']).all()
    _,_,rebuilt=recalculate.rebuild(p,dict(state='linear',ghs=p.initial,integrated=False,modules=graph),
                                  {},threading.Event(),lambda _:None)
    np.testing.assert_array_equal(rebuilt['output'],produced['output'])
    assert result.image is pixels and float(result.image.min())==pytest.approx(lo)
    assert result.stars_fits == b'unchanged stars sidecar'


@pytest.mark.parametrize('domain,lo',[('linear', .01),('nonlinear', -.002)])
def test_studio_range_leaves_other_outputs_unchanged(domain,lo):
    from lumerys_core import syqon
    data=np.full((3,4,3),lo,np.float32)
    s=SyqonSettings(model=syqon.STUDIO)
    result=SyqonResult.capture(syqon.SyqonOutput(data,domain,None),'stamp',s,'linear',(0,0),native_input=data)
    assert result.chain_pixels(data) is data
