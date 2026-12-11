from threading import Event

import numpy as np
import pytest

from lumerys_core import hybrid_stretch as hybrid, multichannel_stretch as module


def test_failed_auto_preserves_sky_and_keeps_manual_validation():
    sky, sigma = .00184056, .0005651
    analysis = hybrid.Analysis(sky, (0., 0.), sigma, (None, None), 'Measured sky')
    with pytest.raises(ValueError, match='protected sky interval cannot be preserved'):
        hybrid.build_curve(analysis, hybrid.INITIAL)
    x = np.linspace(sky - 2.5*sigma, sky + 2.5*sigma, 64)
    xx = np.broadcast_to(x, (16,64))
    image = np.stack((xx, xx, xx), axis=-1)
    cache = {'analysis':analysis}
    def run(settings=module.Settings()):
        return module.render(image,settings,dict,cache,'source',(0,0),'linear',Event())
    rgb,bundle,diagnostic = run()
    assert diagnostic['anchored']
    assert 'Hα, OIII: using the conservative reference stretch' in diagnostic['message']
    assert len(bundle.planes)==2 and bundle.sii_origin=='absent'
    assert np.isfinite(rgb).all()
    np.testing.assert_allclose(rgb[0,:,0],hybrid.reference(x),atol=1e-7)
    np.testing.assert_array_equal(run()[0], rgb)
    with pytest.raises(ValueError, match='Settings kept'):
        run(module.Settings(parameters=(hybrid.INITIAL,None,None)))
    np.testing.assert_array_equal(run()[0], rgb)
