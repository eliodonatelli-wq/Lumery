"""Exercise the packaged launcher and its private ZIP in a clean interpreter."""
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile


def test_packaged_launcher(tmp_path):
    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, str(root / 'tools/build_rc7.py'), str(tmp_path / 'build')], check=True)
    with ZipFile(tmp_path / 'build/Lumerys_0.11.0-rc7_AstroSuite.zip') as archive:
        archive.extractall(tmp_path)
    script = """
import runpy, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from PyQt6.QtWidgets import QApplication, QMessageBox
folder = Path(sys.argv[1])
lib = folder / '_lumerys_rc7_lib.zip'
sys.path.insert(0, str(lib))
from lumerys_rc7.lumerys_core.ui import ChainDialog
from lumerys_rc7.lumerys_core.model import Pipeline
from lumerys_rc7.lumerys_core.multichannel_stretch import Settings
from lumerys_rc7.lumerys_core.palette_native import NativePaletteSettings
assert str(lib) in sys.modules[Pipeline.__module__].__file__
source = np.random.default_rng(83).uniform(.01,.04,(96,96,3)).astype('float32')
entered = []
def exercise(dialog):
    entered.append(True)
    p = dialog.pipeline
    producer = dialog.canvas.add_module('multichannel_stretch')
    consumer = dialog.canvas.add_module('palette_native')
    dialog.graph_changed()
    editor = dialog.editors[consumer.key]
    checkbox = editor.controls['synthetic']
    preset = editor.controls['palette']
    assert checkbox.isHidden() and not checkbox.isEnabled()
    preset.setCurrentText('Foraxx SHO · synthetic SII')
    assert not checkbox.isChecked()
    dialog.editors[producer.key].bypass.setChecked(True)
    assert checkbox.isEnabled() and not checkbox.isHidden()
    preset.setCurrentText('Foraxx HOO')
    preset.setCurrentText('Foraxx SHO · synthetic SII')
    assert checkbox.isChecked()
    dialog.editors[producer.key].bypass.setChecked(False)
    assert not checkbox.isEnabled()
    dialog.editors[producer.key].bypass.setChecked(True)
    assert checkbox.isEnabled() and checkbox.isChecked()
    mods = [dict(id='m',kind='multichannel_stretch',bypass=False,settings=Settings(synthesize_missing_sii=True)),
            dict(id='p',kind='palette_native',bypass=False,settings=NativePaletteSettings(palette='Foraxx SHO · synthetic SII', synthetic=True))]
    result = p.compute_serial('linear', p.initial, False, mods, 1)
    assert result['gas_outputs']['p'].sii_origin == 'synthetic'
    assert dialog.windowTitle() == 'Lumerys RC7'
    return 0
app = QApplication([])
host = SimpleNamespace(get_image=lambda:source, active_document=lambda:SimpleNamespace(metadata={}),
                       open_new_document=lambda *a:None, log=print)
launcher = runpy.run_path(str(folder/'Lumerys_RC7.py'))
with patch.object(ChainDialog, 'exec', new=exercise), patch.object(QMessageBox,'critical',side_effect=AssertionError):
    launcher['run'](host)
    assert entered == [True]
"""
    subprocess.run([sys.executable, '-I', '-B', '-c', script, str(tmp_path/'lumerys_rc7')],
                   cwd=tmp_path, env=dict(os.environ, QT_QPA_PLATFORM='offscreen'), check=True)
