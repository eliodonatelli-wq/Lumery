from dataclasses import replace
import numpy as np

from lumerys_core.palette_native import NativePaletteSettings, render
from lumerys_core.tone_curve import evaluate, IDENTITY


def test_histogram_inputs_follow_processing_order():
    img=np.random.default_rng(52).uniform(.02,.35,(51,63,3))
    points=((0.,0.),(.35,.55),(1.,1.))
    settings=NativePaletteSettings(gas_curves=(points,IDENTITY,IDENTITY),gains=(.75,1.,1.),
                                   rgb_curves=(points,IDENTITY,IDENTITY),curve_amount=50.)
    rgb,diag=render(img,settings)
    red=img[...,0]
    mixed=(red+.5*(evaluate(red,points)-red))*.75
    np.testing.assert_array_equal(diag['curve_inputs'][0],red)
    np.testing.assert_array_equal(diag['curve_inputs'][3],mixed)
    np.testing.assert_array_equal(rgb[...,0],mixed+.5*(evaluate(mixed,points)-mixed))
    np.testing.assert_array_equal(diag['curve_histograms'][3][1],np.histogram(rgb[...,0],256,(0,1))[0])
    disabled,_=render(img,replace(settings,curve_amount=0))
    np.testing.assert_array_equal(disabled[...,0],red*.75)
