import sys
import time
from types import SimpleNamespace
import threading

import numpy as np
from PyQt6.QtWidgets import QApplication
import pytest

from lumerys_core.star_node import input_stamp
from lumerys_core.star_separation import run_cli
from lumerys_core.ui import ChainDialog


def test_running_phase_requires_a_started_process(tmp_path):
    notices = []
    with pytest.raises(OSError):
        run_cli([str(tmp_path/'missing')],tmp_path,threading.Event(),notices.append)
    assert not notices
    run_cli([sys.executable,'-c','pass'],tmp_path,threading.Event(),notices.append)
    assert notices == ['StarNet 2.1 is running…']


@pytest.mark.parametrize('outcome', ['success','cancel','error'])
def test_activity_and_final_status(monkeypatch, outcome):
    app = QApplication.instance() or QApplication([])
    img = np.linspace(.02,.2,48*64).reshape(48,64)
    host = SimpleNamespace(starnet_paths=lambda:('executable','weights'), log=lambda *_:None)
    dialog=ChainDialog(img,host=host)
    dialog.state.setCurrentIndex(1)
    node=dialog.canvas.add_module('separate_stars')
    editor=dialog.editors[node.key]
    editor.show()
    state,ghs,integrated,upstream,_=editor.current_input()
    editor.ingress=(dialog.pipeline.source,(0,0),input_stamp(
        dialog.pipeline,state,ghs,integrated,upstream,None),'linear')
    started=threading.Event()
    release=threading.Event()
    def mock(source,crop,exe,weights,cancel,progress,*,state):
        progress('StarNet 2.1 is running…')
        started.set()
        if not release.wait(5):
            raise RuntimeError('Test synchronization failed')
        if outcome=='error':
            raise ValueError('StarNet exited with an error.')
        return source*.5,source*.5
    monkeypatch.setattr('lumerys_core.star_separation_editor.separate',mock)
    def spin_until(condition):
        deadline=time.monotonic()+7
        while not condition():
            assert time.monotonic()<deadline,editor.status.text()
            app.processEvents()
            time.sleep(.005)
    editor.start()
    try:
        assert not editor.activity.isHidden()
        assert editor.activity.minimum()==editor.activity.maximum()==0
        spin_until(lambda:started.is_set() and 'is running' in editor.status.text())
        if outcome=='cancel':
            editor.cancel()
            assert editor.status.text()=='Cancelling…'
    finally:
        release.set()
    spin_until(lambda:editor.event is None)
    assert editor.activity.isHidden()
    assert editor.status.text()=={
      'success':'Starless is ready for downstream nodes.',
      'cancel':'Job cancelled.',
      'error':'StarNet exited with an error.'}[outcome]
    dialog.timer.stop()
    editor.close()
    dialog.close()
