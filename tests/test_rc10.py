import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import numpy as np
from lumerys_core.filament_wavelet import WaveletSettings, apply, weights

def sample():
    y,x=np.mgrid[:256,:320].astype(np.float32)
    return (.30 + .091*np.exp(-((x-65)/3)**2) - .08*np.exp(-((x-160)/5)**2)
            + .12*np.exp(-((x-245)/22)**2)).astype('float32')

def test_zero_and_flat():
    a=sample()
    assert apply(a,WaveletSettings())[0] is a
    f=np.full_like(a,.3)
    np.testing.assert_array_equal(apply(f,WaveletSettings(fine=100,medium=100,large=100))[0],f)

def test_signed_and_additive():
    a=sample()
    ds=[]
    for field in ('fine','medium','large'):
        result,_=apply(a,WaveletSettings(**{field:60}))
        assert np.isfinite(result).all()
        ds.append(result-a)
    out,_=apply(a,WaveletSettings(fine=60,medium=60,large=60))
    np.testing.assert_allclose(out-a,sum(ds),atol=2e-7)
    assert out[130,65]>a[130,65] and out[130,160]<a[130,160]
    assert weights(WaveletSettings(fine=60,fine_scale=-40)) != weights(WaveletSettings(fine=60,fine_scale=40))

def test_rgb_cache_and_proxy():
    a=sample()
    a=np.stack((a,a*.8,a*.55),axis=-1)
    first,bank=apply(a,WaveletSettings(fine=50,medium=60,large=30),cache_limit=a.nbytes*4)
    s=WaveletSettings(fine=55,medium=60,large=30)
    second,_=apply(a,s,bank=bank,cache_limit=a.nbytes*4)
    fresh,_=apply(a,s)
    np.testing.assert_allclose(second,fresh,atol=2e-7)
    np.testing.assert_allclose(first[...,0]*.55,first[...,2],atol=2e-7)
    for divisor in (2,4,8):
        result,_=apply(a[::divisor,::divisor],s,divisor)
        assert np.isfinite(result).all()

def test_packaged_ui(tmp_path):
    root=Path(__file__).resolve().parents[1]
    build=tmp_path/'build'
    subprocess.run([sys.executable,str(root/'tools/build_rc10.py'),str(build)],check=True)
    with ZipFile(build/'Lumerys_0.11.0-rc10_AstroSuite.zip') as archive:
        archive.extractall(tmp_path)
    run=r'''
import runpy,sys
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication,QMessageBox
folder=Path(sys.argv[1])
sys.path.insert(0,str(folder/'_lumerys_rc10_lib.zip'))
from lumerys_rc10.lumerys_core.ui import ChainDialog
from lumerys_rc10.lumerys_core.node_canvas import MODULE_CATALOG
app=QApplication([])
y,x=np.mgrid[:128,:160].astype('float32')
mono=.3+.05*np.exp(-((x-47)/3)**2)-.08*np.exp(-((x-100)/6)**2)
rgb=np.stack((mono,.8*mono,.55*mono),axis=-1).astype('float32')
seen=[]
def exercise(dialog):
 dialog.show()
 from lumerys_rc10.lumerys_core import __version__
 assert __version__=='0.11.0-rc10' and dialog.windowTitle()=='Lumerys RC10'
 assert [t for _,t in MODULE_CATALOG]==sorted((t for _,t in MODULE_CATALOG),key=str.casefold)
 assert ('filament_wavelet','Filament Enhancer') in MODULE_CATALOG
 assert not any(kind=='filament' for kind,_ in MODULE_CATALOG)
 assert set(dialog.workflow_buttons)=={'broadband_rgb','dual_band'}
 dialog.state.setCurrentIndex(2)
 node=dialog.canvas.add_module('filament_wavelet')
 ed=dialog.editors[node.key]
 assert len(ed.spins)==7 and ed.spins['mix'].value()==100
 assert all(s.value()==0 for k,s in ed.spins.items() if k!='mix')
 ed.show();app.processEvents()
 for width in (570,720):
  ed.resize(width,430);app.processEvents()
  assert len({(s.x(), s.width()) for s in ed.sliders.values()})==1
  assert min(s.width() for s in ed.sliders.values())>150
 ed.spins['fine'].setValue(65);ed.spins['medium'].setValue(45)
 ed.spins['medium_scale'].setValue(20);ed.spins['large'].setValue(35)
 deadline=monotonic()+15
 while dialog.busy or dialog.pending or dialog.timer.isActive():
  assert monotonic()<deadline,dialog.status.text()
  app.processEvents();QTest.qWait(8)
 assert dialog.displayed and not dialog.displayed.get('processing_error'),dialog.status.text()
 assert np.isfinite(dialog.displayed['output']).all()
 assert not np.array_equal(dialog.displayed['output'],dialog.displayed['base'])
 project=dialog.pipeline.serial_project(dialog.snapshot())
 reopened=dialog.pipeline.load_serial_project(project)
 assert reopened['modules'][0]['settings']==ed.settings()
 project['versions']['filament_wavelet']='0.1.0-wavelet'
 del project['modules'][0]['settings']['mix']
 assert dialog.pipeline.load_serial_project(project)['modules'][0]['settings'].mix==100
 old_node=dialog.canvas.add_module('filament')
 assert dialog.editors[old_node.key].kind=='filament'
 old_saved=dialog.pipeline.serial_project(dialog.snapshot())
 assert [m['kind'] for m in dialog.pipeline.load_serial_project(old_saved)['modules']]==['filament_wavelet','filament']
 ed.reset();assert ed.spins['mix'].value()==100
 assert all(s.value()==0 for k,s in ed.spins.items() if k!='mix')
 dialog.timer.stop();dialog.close();seen.append(True);return 0
host=SimpleNamespace(get_image=lambda:rgb,active_document=lambda:SimpleNamespace(metadata={}),open_new_document=lambda *a:None,log=print)
launcher=runpy.run_path(str(folder/'Lumerys_RC10.py'))
assert launcher['SCRIPT_GROUP']=='Environments' and launcher['SCRIPT_NAME']=='Lumerys RC10'
with patch.object(ChainDialog,'exec',new=exercise),patch.object(QMessageBox,'critical',side_effect=AssertionError):
 launcher['run'](host)
assert seen==[True]
'''
    subprocess.run([sys.executable,'-I','-B','-c',run,str(tmp_path/'lumerys_rc10')],
                   cwd=tmp_path,env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),check=True)

def test_global_mix():
    a=sample()
    for image in (a,np.stack((a,a*.7,a*.5),axis=-1)):
        settings=dict(fine=70,medium=45,large=30,fine_scale=-20)
        full,bank=apply(image,WaveletSettings(**settings),cache_limit=image.nbytes*8)
        zero,keep=apply(image,WaveletSettings(**settings,mix=0),bank=bank)
        assert zero is image and keep is bank
        blended,_=apply(image,WaveletSettings(**settings,mix=25),bank=bank)
        np.testing.assert_allclose(blended,image*.75+full*.25,atol=2e-7)
