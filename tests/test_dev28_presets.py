"""Check the two starting presets through the packaged Astro Suite entry point."""
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile


def test_packaged_starting_presets(tmp_path):
    root = Path(__file__).resolve().parents[1]
    build = tmp_path / 'build'
    subprocess.run([sys.executable, str(root / 'tools/build_dev28.py'), str(build)], check=True)
    with ZipFile(build / 'Lumerys_0.11.0-dev28_AstroSuite.zip') as archive:
        archive.extractall(tmp_path)
    run = """
import runpy, sys
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox
folder = Path(sys.argv[1])
sys.path.insert(0,str(folder / '_lumerys_dev28_lib.zip'))
from lumerys_dev28.lumerys_core.ui import ChainDialog
app=QApplication([])
rgb=np.random.default_rng(42).uniform(.01,.08,(128,160,3)).astype('float32')
active=rgb
route="broadband_rgb"
new_docs=[]
seen=[]
def exercise(dialog):
    dialog.show()
    assert {k:b.text() for k,b in dialog.workflow_buttons.items()}=={
        'broadband_rgb':'Broadband RGB','dual_band':'Dual Band · HOO'}
    button=dialog.workflow_buttons[route]
    if active.ndim==2:
        assert not any(b.isEnabled() for b in dialog.workflow_buttons.values())
        dialog.load_suggested_workflow('dual_band')
        assert not dialog.canvas.modules
    else:
        dialog.load_suggested_workflow('narrowband')
        assert not dialog.canvas.modules
        assert button.isEnabled()
        dialog.state.setCurrentIndex(1)
        button.click()
        nodes=dialog.canvas.ordered_modules()
        expected=['stretch','curves'] if route=='broadband_rgb' else [
            'multichannel_stretch','palette_native','stretch','curves']
        assert [node.kind for node in nodes]==expected
        keys=['input',*(node.key for node in nodes),'output']
        assert set(dialog.canvas.edges)==set(zip(keys,keys[1:]))
        visual=[dialog.canvas.input,*nodes,dialog.canvas.output]
        assert len({node.pos().x() for node in visual})==1
        assert all(a.sceneBoundingRect().bottom()<b.sceneBoundingRect().top()
                   for a,b in zip(visual,visual[1:]))
        assert all(dialog.canvas.sceneRect().contains(n.sceneBoundingRect()) for n in visual)
        if route=='dual_band':
            multichannel,palette,stretch,curves=(dialog.editors[node.key] for node in nodes)
            assert multichannel.settings().source=='rgb_estimate'
            assert not multichannel.settings().synthesize_missing_sii
            assert palette.settings().palette=='HOO' and not palette.settings().synthetic
            assert stretch.bypass.isChecked() and not curves.bypass.isChecked()
        assert dialog.workflow_box.isHidden()
        assert dialog.resolved_state()=='linear'
        deadline=monotonic()+15
        while dialog.busy or dialog.pending or dialog.timer.isActive():
            assert monotonic()<deadline,dialog.status.text()
            app.processEvents()
            QTest.qWait(10)
        assert dialog.displayed and not dialog.displayed.get('processing_error'),dialog.status.text()
        assert dialog.displayed['output'].shape[-1]==3
        assert np.isfinite(dialog.displayed['output']).all()
        assert dialog.displayed['output'].max() > rgb.max()
        if route=='dual_band':
            from threading import Event
            snapshot=dialog.snapshot()
            output=dialog.pipeline.compute_serial(snapshot['state'],snapshot['ghs'],
                snapshot['integrated'],snapshot['modules'],1,Event(),lambda _:None)
            gas=output['gas_outputs'][nodes[0].key]
            assert len(gas.planes)==2 and gas.sii_origin=='absent'
            assert 'conservative reference stretch' in output['diagnostics'][nodes[0].key]['message']
            assert any('gases from Multichannel Stretch' in str(note) for note in output['notes'])
            np.testing.assert_allclose(output['output'][...,1],output['output'][...,2])
        assert not new_docs
    seen.append(True)
    dialog.timer.stop()
    dialog.close()
    return 0
host=SimpleNamespace(get_image=lambda:active, active_document=lambda:SimpleNamespace(metadata={}),
                     open_new_document=lambda *a:new_docs.append(a),log=print)
launcher=runpy.run_path(str(folder/'Lumerys_DEV28.py'))
assert launcher['SCRIPT_GROUP']=='Environments'
assert launcher['SCRIPT_NAME']=='Lumerys DEV28 Preset Layout'
with patch.object(ChainDialog,'exec',new=exercise),patch.object(QMessageBox,'critical',side_effect=AssertionError):
    for route,active in (('broadband_rgb',rgb),('dual_band',rgb),('dual_band',rgb[...,0])):
        if route=='dual_band' and active.ndim==3:
            from lumerys_dev28.lumerys_core import hybrid_stretch as hybrid
            failure=hybrid.Analysis(.00184056,(0.,0.),.0005651,(None,None),'Measured sky')
            with patch.object(hybrid,'analyze',return_value=failure):
                launcher['run'](host)
        else:
            launcher['run'](host)
assert seen==[True,True,True]
"""
    subprocess.run([sys.executable, '-I', '-B', '-c', run, str(tmp_path / 'lumerys_dev28')],
                   cwd=tmp_path, env=dict(os.environ, QT_QPA_PLATFORM='offscreen'), check=True)
