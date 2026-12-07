import runpy,sys,time
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from dataclasses import replace
import numpy as np
from PyQt6.QtWidgets import QApplication,QMessageBox
from PyQt6.QtTest import QTest
p=Path(sys.argv[1])
sys.path.insert(0,str(next(p.glob('*.zip'))))
from importlib import import_module
ns=p.name
ChainDialog=import_module(ns+'.lumerys_core.ui').ChainDialog
a=np.random.default_rng(1).uniform(.12,.35,(256,384,3)).astype('f')
a[:24]=.001
a[65:190,80:265,0]=.55
app=QApplication([])
def test(d):
 d.state.setCurrentIndex(1)
 d.canvas.add_module('statistical')
 n=d.canvas.add_module('palette_native')
 ed=d.editors[n.key]
 d.point.setCurrentIndex(d.point.findData('output'))
 def idle():
  until=time.monotonic()+25
  while d.busy or d.pending or d.timer.isActive() or not d.recalculate_button.isEnabled():
   assert time.monotonic()<until
   app.processEvents();QTest.qWait(5)
 idle()
 d.roi_button.click();d.open_roi((.25,.3,.65,.7));idle()
 s=replace(ed.settings(),palette='Foraxx SHO · synthetic SII',synthetic=True,gas_curves=ed.settings().gas_curves[:2]+((((.07191,0.),(1.,1.))),))
 ed.restore(s);d.schedule();idle()
 print('regional',d.roi_label.text(),d.roi_overlay.isVisible(),flush=True)
 assert d.roi_overlay.isVisible()
 d.roi_button.click();idle()
 print(d.full_progress_label.text(),d.error_notice.text(),flush=True)
 if 'dev16' in ns:
  assert d.full_progress_label.text()=='Failed' and 'SII sintetico' in d.error_notice.text()
  return 0
 assert d.full_progress_label.text()=='Complete' and not d.error_notice.text()
 assert d.displayed['snapshot']['revision']==d.revision
 result=d.last_output.copy()
 d.recalculate_button.click();idle()
 assert d.full_progress_label.text()=='Complete'
 np.testing.assert_array_equal(d.last_output,result)
 print('identical independent full rebuild')
 return 0
host=SimpleNamespace(open_new_document=lambda *args:None,get_image=lambda:a,active_document=lambda:SimpleNamespace(metadata={}),log=print)
with patch.object(ChainDialog,'exec',test),patch.object(QMessageBox,'critical',side_effect=AssertionError):
 runpy.run_path(str(next(p.glob('*.py'))))['run'](host)
