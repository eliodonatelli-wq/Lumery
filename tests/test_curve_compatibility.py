import numpy as np

from lumerys_core import gas_curves, tone_curve
from lumerys_core.vendor.ghs import output_curve


def test_movable_endpoints_in_legacy_settings():
    levels = np.array([-.01, 0, .05, .2, .5, .95, 1, 1.2])
    for points in (((0, 0), (.2, .14), (1, 1)), ((.05, .03), (.2, .14), (.94, .97))):
        expected = tone_curve.evaluate(levels, points)
        np.testing.assert_allclose(output_curve.apply(levels, points), expected, rtol=0, atol=1e-15)
        settings = gas_curves.validate({'channels': {'Ha': {'points': points}}})
        assert gas_curves.validate(settings) == settings
        h, o, s = gas_curves.transform(levels, levels, levels, {'gas_curves': settings})
        np.testing.assert_array_equal(h, expected)
        assert o is levels and s is levels
