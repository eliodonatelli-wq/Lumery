from threading import Event
import numpy as np
import pytest
from PyQt6.QtWidgets import QApplication

from lumerys_core.model import Pipeline, reduce_image
from lumerys_core.multichannel_stretch import Settings
from lumerys_core.palette_native import NativePaletteSettings
from lumerys_core.ui import Events, ImagePreview, Job


def run_job(pipeline, snapshot, render=False):
    results = []
    events = Events()
    events.done.connect(results.append)
    Job(pipeline, snapshot, events, Event(), render).run()
    result, = results
    assert 'error' not in result, result.get('error')
    return result


@pytest.mark.parametrize('divisor', [4, 1])
@pytest.mark.parametrize('mode', ['HOO', 'SHO'])
def test_reference_display_and_export(divisor, mode):
    app = QApplication.instance() or QApplication([])
    image = np.random.default_rng(42).uniform(.01, .04, (96, 96, 3)).astype('float32')
    pipeline = Pipeline(image)
    nodes = [dict(id='m', kind='multichannel_stretch', bypass=False,
                  settings=Settings(synthesize_missing_sii=mode=='SHO')),
             dict(id='p', kind='palette_native', bypass=False,
                  settings=NativePaletteSettings(palette=mode))]
    snapshot = dict(state='linear', ghs=pipeline.initial, integrated=False,
                    modules=nodes, divisor=divisor, format='Host document',
                    exports=dict(components=True, rgb=False, palette_source='p'))
    before = run_job(pipeline, snapshot, render=True)
    output = before['output'].copy()
    planes = {k: v.copy() for k, v in before['auxiliary'].items()}
    assert len(planes) == (3 if mode=='SHO' else 2)
    expected = reduce_image(output, divisor)
    widget = ImagePreview()
    for key in ('m', 'p', 'output'):
        view = run_job(pipeline, dict(snapshot, preview_point=key))
        assert view['view_state'] == 'nonlinear' and not view['display_applied']
        np.testing.assert_array_equal(view['view_mapped'], expected)
        np.testing.assert_array_equal(view['view_raw'], expected)
        widget.show_image(np.clip(view['view_mapped'], 0, 1), view['view_shape'])
        widget.native()
        widget.fit()
    for enabled in (True, False):
        view = run_job(pipeline, dict(snapshot, preview_point='input', display_auto=enabled))
        mapped, applied = pipeline.visualize(view['view_raw'], 'linear', enabled)
        assert applied == view['display_applied'] == enabled
        np.testing.assert_array_equal(mapped, view['view_mapped'])
    after = run_job(pipeline, snapshot, render=True)
    np.testing.assert_array_equal(output, after['output'])
    for name, plane in planes.items():
        np.testing.assert_array_equal(plane, after['auxiliary'][name])
    np.testing.assert_array_equal(pipeline.source, image)
