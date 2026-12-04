from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from astropy.io import fits
from lumerys_core import palette_native as palette, multichannel_stretch as multi
from lumerys_core.model import Pipeline


def image():
    return np.random.default_rng(73).uniform(.01, .04, (96, 96, 3)).astype('float32')


def node(kind, settings):
    return dict(id=kind, kind=kind, bypass=False, settings=settings)


def render(pipeline, settings, mode='HOO', synthetic=False):
    modules = [node('multichannel_stretch', settings),
               node('palette_native', palette.NativePaletteSettings(palette=mode, synthetic=synthetic))]
    return pipeline.compute_serial('linear', pipeline.initial, False, modules, 1)


def test_cached_palette_switch_and_invalidation(monkeypatch):
    p = Pipeline(image())
    settings = multi.Settings(synthesize_missing_sii=True)
    acquire = Mock(wraps=multi.acquire)
    stretch = Mock(wraps=multi.hybrid.build_curve)
    monkeypatch.setattr(multi, 'acquire', acquire)
    monkeypatch.setattr(multi.hybrid, 'build_curve', stretch)
    monkeypatch.setattr(palette, 'acquire', Mock(side_effect=AssertionError('second acquisition')))
    monkeypatch.setattr(palette, 'stretch_gases', Mock(side_effect=AssertionError('second stretch')))
    first = render(p, settings)
    bundle = first['gas_outputs']['palette_native']
    h, o, s = bundle.planes
    assert bundle.sii_origin == 'synthetic'
    assert multi.gas_names(bundle)[2] == 'SII_Synthetic_stretched'
    raw = p.multichannel_cache['multichannel_stretch'][1]['raw']
    np.testing.assert_allclose(raw[..., 2], raw[..., 0] - .25 * raw[..., 1])
    second = render(p, settings, 'SHO', synthetic=True)
    assert second['diagnostics']['palette_native']['synthetic_sii']
    np.testing.assert_allclose(second['output'], np.stack((s, h, o), -1))
    np.testing.assert_array_equal(render(p, settings)['output'], first['output'])
    assert acquire.call_count == 1 and stretch.call_count == 3
    off = multi.Settings()
    result = render(p, off)
    assert result['gas_outputs']['palette_native'].sii_origin == 'absent'
    assert len(result['gas_outputs']['palette_native'].planes) == 2
    with pytest.raises(ValueError, match='SHO requires SII'):
        render(p, off, 'SHO')
    np.testing.assert_array_equal(render(p, settings)['output'], first['output'])


def test_supplied_sii_has_priority(tmp_path):
    rgb = image()
    paths = []
    for i, name in enumerate(('Ha', 'OIII', 'SII')):
        path = tmp_path / (name + '.fits')
        fits.writeto(path, rgb[..., i])
        paths.append(str(path))
    p = Pipeline(rgb)
    settings = multi.Settings('fits_channels', *paths, alignment_confirmed=True)
    baseline = render(p, settings, 'SHO')
    actual = render(p, replace(settings, synthesize_missing_sii=True), 'SHO', synthetic=True)
    assert actual['gas_outputs']['palette_native'].sii_origin == 'supplied'
    assert not actual['diagnostics']['palette_native']['synthetic_sii']
    np.testing.assert_array_equal(actual['output'], baseline['output'])
    raw = p.multichannel_cache['multichannel_stretch'][1]['raw']
    np.testing.assert_array_equal(raw[..., 2], rgb[..., 2])


def test_ordinary_rgb():
    rgb = image()
    h = rgb[..., 0].astype(float)
    o = (rgb[..., 1].astype(float) + rgb[..., 2]) / 2
    for mode, synthetic, expected in [('HOO', False, (h, o, o)), ('SHO', True, (h-.25*o, h, o))]:
        output, diagnostic = palette.render(rgb, palette.NativePaletteSettings(palette=mode, synthetic=synthetic))
        np.testing.assert_allclose(output, np.stack(expected, -1))
        assert diagnostic['synthetic_sii'] == synthetic


def test_recipe_and_editor():
    from PyQt6.QtWidgets import QApplication, QWidget
    from lumerys_core.multichannel_editor import MultichannelEditor
    app = QApplication.instance() or QApplication([])
    p = Pipeline(image())
    settings = multi.Settings(synthesize_missing_sii=True)
    snapshot = dict(state_index=1, ghs=p.initial, integrated=False, divisor=1, format='Host document',
                    path='', modules=[node('multichannel_stretch', settings)])
    recipe = p.serial_project(snapshot)
    def restore():
        return p.load_serial_project(recipe)['modules'][0]['settings']
    assert restore() == settings
    del recipe['modules'][0]['settings']['synthesize_missing_sii']
    owner = QWidget()
    owner.pipeline = p
    owner.schedule = Mock()
    editor = MultichannelEditor(owner, 'm', 'Stretch')
    editor.restore(restore())
    assert not editor.settings().synthesize_missing_sii
    editor.synthesis.click()
    assert editor.settings() == settings and editor.gases.isTabVisible(2)
    assert 'synthetic SII' in editor.composition.text()


@pytest.mark.parametrize('origin', ['absent', 'synthetic', 'supplied'])
def test_foraxx_preset_cycle(origin, tmp_path, monkeypatch):
    rgb = image()
    p = Pipeline(rgb)
    settings = multi.Settings(synthesize_missing_sii=origin == 'synthetic')
    if origin == 'supplied':
        files = []
        for i in range(3):
            f = tmp_path / f'{i}.fits'
            fits.writeto(f, rgb[..., i])
            files.append(str(f))
        settings = multi.Settings('fits_channels', *files, alignment_confirmed=True)
    acquire = Mock(wraps=multi.acquire)
    stretch = Mock(wraps=multi.hybrid.build_curve)
    monkeypatch.setattr(multi, 'acquire', acquire)
    monkeypatch.setattr(multi.hybrid, 'build_curve', stretch)
    monkeypatch.setattr(palette, 'acquire', Mock(side_effect=AssertionError('local synthesis or extraction')))
    monkeypatch.setattr(palette, 'stretch_gases', Mock(side_effect=AssertionError('second stretch')))
    first = render(p, settings, 'Foraxx HOO')
    if origin == 'absent':
        with pytest.raises(ValueError, match='Supply SII or enable SII synthesis'):
            render(p, settings, palette.FORAXX[1], synthetic=True)
    else:
        for flag in (True, False):
            sho = render(p, settings, palette.FORAXX[1], synthetic=flag)
            h, o, sulfur = sho['gas_outputs']['palette_native'].planes
            scale = max(1., h.max(), o.max(), sulfur.max())
            h, o, sulfur = h/scale, o/scale, sulfur/scale
            weight = o**(1-o)
            np.testing.assert_allclose(sho['output'][...,0], weight*sulfur + (1-weight)*h)
            assert sho['diagnostics']['palette_native']['synthetic_sii'] == (origin == 'synthetic')
    last = render(p, settings, 'Foraxx HOO', synthetic=True)
    np.testing.assert_array_equal(first['output'], last['output'])
    assert acquire.call_count == 1
    assert stretch.call_count == (2 if origin == 'absent' else 3)
    with pytest.raises(ValueError, match='custom matrix'):
        palette.render(None, palette.NativePaletteSettings(palette='Foraxx HOO', custom_matrix=True),
                       prepared=first['gas_outputs']['palette_native'])


def test_composite_contrast_and_exports(monkeypatch):
    from lumerys_core.outputs import auxiliary_images
    p = Pipeline(image())
    s = multi.Settings()
    nodes = [node('multichannel_stretch', s)]
    def run():
        result = p.compute_serial('linear', p.initial, False, nodes, 1)
        snapshot = dict(modules=nodes, exports=dict(components=True, rgb=True, palette_source=nodes[0]['id']))
        return result, auxiliary_images(p, snapshot, result)
    # Supply a known reliable sky to the small fixture.
    analysis = multi.hybrid.Analysis(.02, (0., 0.), .001, (multi.hybrid.INITIAL,)*2, 'test sky')
    monkeypatch.setattr(multi.hybrid, 'analyze', lambda planes: analysis)
    baseline, exported = run()
    bundle = baseline['gas_outputs'][nodes[0]['id']]
    np.testing.assert_array_equal(baseline['output'], multi.hybrid.compose(bundle.planes))
    def unexpected(*args):
        raise AssertionError('changing RGB contrast rebuilt a gas')
    monkeypatch.setattr(multi, 'acquire', unexpected)
    monkeypatch.setattr(multi.hybrid, 'build_curve', unexpected)
    nodes[0]['settings'] = replace(s, luminance_contrast=.5)
    changed, actual = run()
    assert np.any(actual['R'] != exported['R'])
    for i, key in enumerate('RGB'):
        np.testing.assert_array_equal(actual[key], changed['output'][...,i])
    for key in exported.keys() - set('RGB'):
        np.testing.assert_array_equal(exported[key], actual[key])
    nodes.append(node('palette_native', palette.NativePaletteSettings()))
    result, _ = run()
    np.testing.assert_array_equal(result['output'], baseline['output'])
    recipe = p.serial_project(dict(modules=nodes, state_index=1, ghs=p.initial, integrated=False,
                                   divisor=1, format='Host document', path=''))
    assert p.load_serial_project(recipe)['modules'][0]['settings'].luminance_contrast == .5
    del recipe['modules'][0]['settings']['luminance_contrast']
    assert p.load_serial_project(recipe)['modules'][0]['settings'].luminance_contrast == 0


def test_edge_pixels_and_missing_sky():
    rgb = np.array([[(0.,0.,0.), (.1,.1,.1), (.2,.3,.4), (.999999,.8,.7),
                     (1.,.5,.2), (1.1,.4,.5), (-.01,.5,.8)]])
    original = rgb.copy()
    multi.apply_luminance_contrast(rgb, None, 1.)
    np.testing.assert_array_equal(rgb, original)
    multi.apply_luminance_contrast(rgb, .15, 1.)
    np.testing.assert_array_equal(rgb[:, [0,1,4,5,6]], original[:, [0,1,4,5,6]])
    assert np.all(rgb[:,2:4] > original[:,2:4]) and np.max(rgb[:,2:4]) < 1
    np.testing.assert_allclose(rgb[:,2:4]/rgb[:,2:4,:1], original[:,2:4]/original[:,2:4,:1])
