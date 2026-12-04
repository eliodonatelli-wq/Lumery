from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PyQt6.QtWidgets import QApplication, QWidget
from lumerys_core import hybrid_stretch as engine
from lumerys_core.multichannel_editor import MultichannelEditor, limit_transition


@pytest.fixture
def inspector():
    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    owner.pipeline = SimpleNamespace(source=np.zeros((4, 4, 3)))
    owner.schedule = Mock()
    ed = MultichannelEditor(owner, 'm', 'Gas controls')
    sky, sigma = .0174824, .00007375
    params = (engine.INITIAL, replace(engine.INITIAL, center=sky + 3.5*sigma,
                                     width=2*sigma), engine.INITIAL)
    ed.update_diagnostics(dict(anchored=True, sky=sky, sigma=sigma, curves=(),
                               message='Auto transition is at its minimum width', suggestions=params))
    yield ed, owner


@pytest.mark.parametrize('index', [0, 1, 2])
def test_drag_center_and_edit_width(inspector, index):
    ed, owner = inspector
    center, width = ed.fields[index][2:4]
    old_width = width.value
    received = []
    owner.schedule.side_effect = lambda: received.append(ed.settings().parameters[index])
    center.slider.setValue(0)
    p = received[-1]
    assert p.width == old_width
    assert engine.transition_valid(ed.data['sky'], ed.data['sigma'], p)
    assert p.center == pytest.approx(ed.data['sky']+ed.data['sigma']*p.protection+old_width/2, abs=1e-9)
    width.number.setValue(1)
    assert received[-1].center == p.center
    assert all(engine.transition_valid(ed.data['sky'], ed.data['sigma'], q) for q in received)
    center.number.setValue(.98)
    width.slider.setValue(100000)
    assert received[-1].width == pytest.approx(.04, abs=1e-9)
    width.number.setValue(.012345678)
    assert received[-1].width == .012345678
    assert received[-1].protection == 2.5


def test_refresh_and_auto_minimum(inspector):
    ed, owner = inspector
    ed.fields[1][2].slider.setValue(0)
    ed.auto_gas(1)
    assert ed.overrides[1] is None
    assert ed.fields[1][3].value == 2 * ed.data['sigma']
    assert 'minimum width' in ed.data['message']
    ed.update_diagnostics(dict(ed.data, sky=.04))
    ed.fields[0][4].number.setValue(3.)
    ed.fields[0][2].number.setValue(.01)
    p = ed.overrides[0]
    assert engine.transition_valid(.04, ed.data['sigma'], p)
    assert p.protection == 3.
    assert p.center == pytest.approx(.04 + 3*ed.data['sigma'] + p.width/2, abs=1e-9)
    assert limit_transition(.04, .01, replace(p, width=1), 'center', 9) is None
