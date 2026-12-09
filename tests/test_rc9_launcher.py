"""Exercise the packaged launcher and its private ZIP in a clean interpreter."""
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile


def test_packaged_launcher(tmp_path):
    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, str(root / 'tools/build_rc9.py'), str(tmp_path / 'build')], check=True)
    with ZipFile(tmp_path / 'build/Lumerys_0.11.0-rc9_AstroSuite.zip') as archive:
        archive.extractall(tmp_path)
    script = """
import runpy, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from PyQt6.QtWidgets import QApplication, QMessageBox
folder = Path(sys.argv[1])
lib = folder / '_lumerys_rc9_lib.zip'
sys.path.insert(0, str(lib))
from lumerys_rc9.lumerys_core.ui import ChainDialog
from lumerys_rc9.lumerys_core.model import Pipeline
from lumerys_rc9.lumerys_core.multichannel_stretch import Settings
from lumerys_rc9.lumerys_core.palette_native import NativePaletteSettings
assert str(lib) in sys.modules[Pipeline.__module__].__file__
source = np.random.default_rng(83).uniform(.01,.04,(96,96,3)).astype('float32')
entered = []
def exercise(dialog):
    from lumerys_rc9.lumerys_core.node_canvas import NodeCanvas
    grid=NodeCanvas(lambda *args:None)
    grid.resize(360,700)
    grid.show()
    grid.add_module('stretch')
    for width,height in [(360,700),(285,665),(280,665),(410,665)]:
        grid.resize(width,height)
        states=[]
        for _ in range(60):
            app.processEvents()
            states.append((grid.viewport().size(),grid.transform().m11(),
                           grid.horizontalScrollBar().isVisible(),grid.verticalScrollBar().isVisible()))
        assert all(value==states[-1] for value in states[-30:])
        assert grid.edges and len(grid.ordered_modules())==1
    grid.output.setPos(85,2000)
    grid.expand_scene()
    for _ in range(60):app.processEvents()
    assert grid.verticalScrollBar().maximum()>0
    grid.close()
    entered.append(True)
    syqon = dialog.editors[dialog.canvas.add_module('syqon').key]
    assert syqon.model.count() > 1
    syqon.model.setCurrentIndex(syqon.model.findData('studio-editor'))
    assert syqon.run_button.text() == 'Open SyQon Studio…'
    from PyQt6.QtCore import Qt
    from lumerys_rc9.lumerys_core import syqon_editor
    top = Qt.WindowType.WindowStaysOnTopHint
    dialog.show()
    syqon.show()
    before = syqon.geometry()
    other = dialog.output_editor
    assert syqon.isVisible() and not other.isVisible()
    assert syqon.windowFlags() & top and other.windowFlags() & top
    dialog.busy = False
    with patch.object(syqon, 'current_input', return_value=({'state':'linear','ghs':None,'integrated':False}, [], {})), patch.object(syqon_editor, 'signature', return_value='stamp'), patch.object(dialog.pool, 'start') as start:
        for ending in ('done', 'cancel', 'error', 'launch-error'):
            start.side_effect = RuntimeError('test launch error') if ending == 'launch-error' else None
            syqon.start()
            if ending != 'launch-error':
                assert syqon.event is not None
                assert syqon.windowFlags() & top and other.windowFlags() & top
                assert syqon.studio_handoff and not syqon.isVisible()
                assert dialog.isVisible() and not other.isVisible()
                dialog.open_inspector(syqon.key)
                assert not syqon.isVisible()
                if ending == 'cancel':
                    dialog.cancel()
                    assert syqon.event.is_set() and not syqon.isVisible()
                    syqon.finished({})
                elif ending == 'done':
                    from lumerys_rc9.lumerys_core.syqon import SyqonResult
                    result=SyqonResult.capture(source,'stamp',syqon.params,'linear',(0,0))
                    syqon.finished({'result':(result,0.0)})
                    assert dialog.pipeline.syqon_results[syqon.key] is result
                else:
                    syqon.finished({'error':'test process error'})
            assert syqon.event is None
            assert syqon.windowFlags() & top and other.windowFlags() & top
            assert not syqon.studio_handoff
            assert syqon.isVisible() and syqon.geometry() == before and not other.isVisible()
    syqon.close()
    syqon.bypass.setChecked(True)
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
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from lumerys_rc9.lumerys_core.palette_native import render
    from lumerys_rc9.lumerys_core.curves import process as apply_curves
    preset.setCurrentText("HOO")
    curves = dialog.editors[dialog.canvas.add_module('curves').key]
    for graph, scale, settings, process in (
        (editor.graph, editor.curve_scale, editor.settings, lambda s: render(source,s)[0]),
        (curves.curve, curves.scale, curves.settings, lambda s: apply_curves(source,s)),
    ):
        for index, target in ((0,(.005,.003)),(-1,(.85,.90))):
            scale.setCurrentIndex(int(index == -1))
            before = graph.points[index]
            start = graph.position(*graph.points[index]).toPoint()
            end = graph.position(*target).toPoint()
            QTest.mousePress(graph, Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(graph,end)
            QTest.mouseRelease(graph, Qt.MouseButton.LeftButton, pos=end)
            assert all(a != b for a,b in zip(before,graph.points[index]))
            assert np.allclose(graph.points[index],target,atol=.025)
        saved = settings()
        pixels = process(saved)
        for mode in (0,1):
            scale.setCurrentIndex(mode)
            for value in (0,1e-9,.01,1):
                assert np.allclose(graph.values(graph.position(value,value)),value,atol=1e-14)
            assert settings() == saved
            assert np.array_equal(process(settings()),pixels)
    saved = editor.settings()
    editor.curve_select.setCurrentIndex(4)
    editor.curve_select.setCurrentIndex(0)
    assert editor.settings() == saved
    hdr = dialog.editors[dialog.canvas.add_module('hdr_fusion').key]
    hdr.value.setFocus()
    hdr.value.selectAll()
    QTest.keyClicks(hdr.value, '37')
    QTest.keyClick(hdr.value, Qt.Key.Key_Return)
    assert hdr.slider.value() == 37 and hdr.settings().strength == .37
    hdr.value.stepUp()
    assert hdr.slider.value() == 38
    hdr.channel_blend.setValue(71)
    QTest.mouseDClick(hdr.slider, Qt.MouseButton.LeftButton)
    assert hdr.settings().strength == 1 and hdr.channel_value.value() == .71
    clahe = dialog.editors[dialog.canvas.add_module('clahe').key]
    default_scale = clahe.settings().scale
    clahe.controls['scale'].setValue(59.4)
    assert clahe.sliders['scale'].value() == 594
    QTest.mouseDClick(clahe.sliders['scale'], Qt.MouseButton.LeftButton)
    assert clahe.controls['scale'].value() == default_scale
    palette_control = editor.controls['sii_gain']
    palette_control.readout.setValue(1.45)
    assert abs(palette_control.value()-1.45) < .000001
    palette_control.readout.stepUp()
    assert palette_control.value() > 1.45
    QTest.mouseDClick(palette_control.slider, Qt.MouseButton.LeftButton)
    assert abs(palette_control.value()-palette_control.default) < .000001
    from dataclasses import replace
    stat = dialog.editors[dialog.canvas.add_module('statistical').key]
    old = replace(stat.settings(), curves=True, curves_strength=.12345678901234567, luma_blend=.00000000012345678)
    stat.restore(old)
    assert stat.settings() == old
    field = stat.controls['curves_strength']
    assert field.text().endswith('%')
    field.selectAll()
    QTest.keyClicks(field, '37')
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert stat.settings().curves_strength == .37
    field.stepUp()
    assert stat.settings().curves_strength == .38
    QTest.mouseDClick(stat.sliders['curves_strength'], Qt.MouseButton.LeftButton)
    assert stat.settings().luma_blend == old.luma_blend
    ctrl = editor.controls['protection']
    ctrl.setValue(.00000000012345678)
    editor.controls['sii_gain'].reset_default()
    assert editor.settings().protection == .00000000012345678
    ctrl.setValue(0)
    assert ctrl.readout.text() == '0 %'
    ctrl.readout.stepUp()
    assert ctrl.value() == .01 and ctrl.readout.text() == '1 %'
    assert editor.controls['sii_gain'].readout.text() == '1'
    for kind in ('stretch','parametric','masks','filament','compressor','eq','recombine_stars','background_neutralization','colors','palette'):
        dialog.canvas.add_module(kind)
    mods = [dict(id='m',kind='multichannel_stretch',bypass=False,settings=Settings(synthesize_missing_sii=True)),
            dict(id='p',kind='palette_native',bypass=False,settings=NativePaletteSettings(palette='Foraxx SHO · synthetic SII', synthetic=True))]
    result = p.compute_serial('linear', p.initial, False, mods, 1)
    diagnostic=result['diagnostics']['p']
    editor.update_diagnostics(diagnostic)
    for index in range(6):
        editor.curve_select.setCurrentIndex(index)
        before=diagnostic['curve_inputs'][index]
        expected=np.histogram(before,bins=256,range=(0,1))[0]
        assert np.array_equal(editor.graph.input_histograms[0],expected)
    from dataclasses import replace
    from lumerys_rc9.lumerys_core.curves import input_histograms
    rng=np.random.default_rng(114)
    img=np.stack([rng.beta(a,b,(256,256)) for a,b in ((2,6),(5,3),(8,2))],-1)
    base=NativePaletteSettings()
    rgb,diag=render(img,base)
    for i,expected in enumerate((img[...,0],(img[...,1]+img[...,2])/2,None,img[...,0],rgb[...,1],rgb[...,2])):
        if expected is None: assert diag['curve_inputs'][i] is None
        else: assert np.allclose(expected,diag['curve_inputs'][i])
    editor.restore(base)
    editor.update_diagnostics(diag)
    editor.curve_select.setCurrentIndex(2)
    assert editor.graph.histograms is None and 'No curve input data' in editor.hist_note.text()
    editor.curve_select.setCurrentIndex(0)
    curves.restore(type(curves.settings())())
    curves.update_diagnostics(dict(input_histograms=input_histograms(img)))
    curves.scale.setCurrentIndex(0)
    editor.curve_scale.setCurrentIndex(0)
    from PyQt6.QtWidgets import QTabWidget
    tabs=editor.findChild(QTabWidget)
    tabs.setCurrentIndex(next(i for i in range(tabs.count()) if tabs.tabText(i)=='Curves'))
    import os
    if os.environ.get('LUMERYS_PROOF'):
        proof_folder=Path(os.environ['LUMERYS_PROOF'])
        for panel,title in ((editor,'palette'),(curves,'curves')):
            panel.resize(780,930)
            panel.show()
            app.processEvents()
            assert panel.grab().save(str(proof_folder/(title+'.png')))
            panel.hide()
    editor.curve_select.setCurrentIndex(1)
    dialog.curve_picker=editor
    dialog.displayed=dict(snapshot=dict(revision=dialog.revision,modules=[dict(id=consumer.key)]),diagnostics={consumer.key:dict(diag,native_shape=img.shape)})
    dialog.busy=dialog.pending=False
    dialog.pick_curve_point(20,21)
    assert abs(editor.graph.points[editor.graph.selected][0]-diag['curve_inputs'][1][21,20])<1e-12
    assert result['gas_outputs']['p'].sii_origin == 'synthetic'
    assert dialog.windowTitle() == 'Lumerys RC9'
    return 0
app = QApplication([])
host = SimpleNamespace(get_image=lambda:source, active_document=lambda:SimpleNamespace(metadata={}),
                       open_new_document=lambda *a:None, log=print)
launcher = runpy.run_path(str(folder/'Lumerys_RC9.py'))
with patch.object(ChainDialog, 'exec', new=exercise), patch.object(QMessageBox,'critical',side_effect=AssertionError):
    launcher['run'](host)
    assert entered == [True]
def test_button(dialog):
    from time import monotonic
    from PyQt6.QtTest import QTest
    from lumerys_rc9.lumerys_core import star_separation
    from lumerys_rc9.lumerys_core.curves import process
    from lumerys_rc9.lumerys_core.star_recombine import compose
    dialog.state.setCurrentIndex(1)
    with patch.object(dialog,'launch_pending_freeze',return_value=False):
        nodes=[dialog.canvas.add_module(kind) for kind in ('curves','freeze','separate_stars','freeze','recombine_stars','clahe')]
    curve,f1,stars,f2,recombine,skip=[dialog.editors[n.key] for n in nodes]
    skip.bypass.setChecked(True)
    recombine.mode.setCurrentIndex(recombine.mode.findData('off'))
    dialog.point.setCurrentIndex(dialog.point.findData('output'))
    dialog.timer.stop()
    def click():
        dialog.recalculate_button.click()
        assert dialog.busy
        assert dialog.full_progress_label.text()=='Recalculating full image…' and dialog.full_progress.maximum()==0
        dialog.recalculate_button.click()
        deadline=monotonic()+15
        while dialog.busy and monotonic()<deadline:
            app.processEvents()
            QTest.qWait(5)
        assert not dialog.busy
    def split(image,*args,**kwargs):
        from time import sleep
        sleep(.12)
        return image*.8,image*.2
    with patch.object(dialog.host,'starnet_paths',return_value=('mock','mock')), patch.object(star_separation,'separate',side_effect=split) as backend:
        from PyQt6.QtCore import QTimer
        ticks=[]
        QTimer.singleShot(20,lambda:ticks.append(dialog.busy and dialog.full_progress.maximum()==0))
        painted=[]
        apply_image=dialog.view.show_image
        def observe(*args):
            assert dialog.full_progress.maximum()==0
            result=apply_image(*args)
            painted.append(True)
            return result
        with patch.object(dialog.view,'show_image',side_effect=observe):
            click()
        assert painted and dialog.full_progress_label.text()=='Complete'
        assert ticks==[True]
        assert dialog.last_output is not None, dialog.error_notice.text()
        previous=dialog.last_output.copy()
        tokens=[e.settings().token for e in (f1,stars,f2)]
        curve.curve.set_points(((0.,0.),(.4,.7),(1.,1.)))
        dialog.timer.stop()
        click()
        assert backend.call_count==2
        assert dialog.full_progress_label.text()=='Complete' and dialog.full_progress.value()==1
        assert all(a!=b.settings().token for a,b in zip(tokens,(f1,stars,f2)))
        assert skip.bypass.isChecked() and not f1.bypass.isChecked() and not f2.bypass.isChecked()
        fresh=process(source,curve.settings())
        pair=dialog.pipeline.star_pairs[nodes[2].key]
        np.testing.assert_array_equal(pair.images[0],fresh*.8)
        np.testing.assert_array_equal(pair.images[1],fresh*.2)
        expected=compose(fresh*.8,fresh*.2,0,recombine.settings().intensity,recombine.settings().protect)
        np.testing.assert_array_equal(dialog.last_output,expected)
        np.testing.assert_array_equal(dialog.pipeline.freeze_frames[f2.settings().token],fresh*.8)
        assert not np.array_equal(previous,expected)
        tokens=[e.settings().token for e in (f1,stars,f2)]
        backend.side_effect=ValueError('simulated backend error')
        click()
        assert dialog.full_progress_label.text()=='Failed' and dialog.full_progress.value()==0
        assert backend.call_count==3 and dialog.last_output is None
        assert 'Separate Stars' in dialog.error_notice.text() and 'simulated backend error' in dialog.error_notice.text()
        assert tokens==[e.settings().token for e in (f1,stars,f2)]
        backend.side_effect=split
        QTimer.singleShot(20,lambda:setattr(dialog,'revision',dialog.revision+1))
        click()
        assert dialog.full_progress_label.text()=='Superseded' and dialog.full_progress.value()==0
        QTimer.singleShot(20,lambda:dialog.cancel_token.set())
        click()
        assert dialog.full_progress_label.text()=='Cancelled' and dialog.full_progress.value()==0
    return 0
with patch.object(ChainDialog,'exec',new=test_button), patch.object(QMessageBox,'critical',side_effect=AssertionError):
    launcher['run'](host)

def test_roi(dialog):
    from time import monotonic, perf_counter
    from PyQt6.QtCore import Qt, QPointF, QTimer
    from PyQt6.QtTest import QTest
    from lumerys_rc9.lumerys_core.curves import process
    from lumerys_rc9.lumerys_core import recalculate
    from PyQt6.QtWidgets import QApplication
    dialog.state.setCurrentIndex(1)
    curve=dialog.canvas.add_module('curves')
    editor=dialog.editors[curve.key]
    dialog.show()
    dialog.point.setCurrentIndex(dialog.point.findData('output'))
    dialog.timer.stop()
    dialog.start(False)
    def idle():
        deadline=monotonic()+30
        while dialog.busy or dialog.pending or dialog.timer.isActive() or not dialog.recalculate_button.isEnabled():
            assert monotonic()<deadline,dialog.status.text()
            app.processEvents();QTest.qWait(10)
    idle()
    full=dialog.pipeline
    initial=dialog.displayed
    base=dialog.view.item.pixmap().cacheKey()
    windows={id(w) for w in QApplication.topLevelWidgets() if w.isVisible()}
    assert not dialog.roi_button.isChecked()
    with patch.object(recalculate,'rebuild',side_effect=AssertionError):
        dialog.roi_button.click()
        dialog.roi_button.click()
        idle()
        assert dialog.pipeline is full
    dialog.roi_button.click()
    assert dialog.roi_button.isChecked()
    dialog.view.fit()
    full_zoom=dialog.view.transform().m11()
    for start,end in [((1,1),(7198,159)),((1300,10),(1620,140))]:
        a=dialog.view.mapFromScene(QPointF(*start));b=dialog.view.mapFromScene(QPointF(*end))
        QTest.mousePress(dialog.view.viewport(),Qt.MouseButton.LeftButton,pos=a)
        QTest.mouseMove(dialog.view.viewport(),b)
        QTest.mouseRelease(dialog.view.viewport(),Qt.MouseButton.LeftButton,pos=b)
        idle()
        assert dialog.roi_outline.isVisible() and dialog.roi_overlay.isVisible(),dialog.roi_label.text()
        h,w=dialog.roi_pipeline.source.shape[:2]
        if start[0]==1:assert h*w>1048576,(w,h)
    assert windows=={id(w) for w in QApplication.topLevelWidgets() if w.isVisible()}
    assert dialog.pipeline is full and dialog.displayed is initial
    x,y,r,b=dialog.roi_box
    assert dialog.view.transform().m11()>full_zoom*2
    assert dialog.view.mapToScene(dialog.view.viewport().rect()).boundingRect().contains(dialog.roi_outline.rect())
    old=dialog.roi_overlay.pixmap().cacheKey()
    editor.curve.set_points(((0.,0.),(.45,.58),(1.,1.)))
    idle()
    assert dialog.roi_overlay.pixmap().cacheKey()!=old and dialog.view.item.pixmap().cacheKey()==base
    expected=process(full.source,editor.settings())
    np.testing.assert_array_equal(dialog.roi_pipeline.serial_cache[-1]['output'],expected[y:b,x:r])
    assert dialog.roi_pipeline.freeze_frames is not full.freeze_frames
    with patch.object(dialog,'start',side_effect=AssertionError):
        dialog.export_fits();dialog.render()
    # Toggle off while a regional worker still owns the old revision.
    editor.curve.set_points(((0.,0.),(.4,.65),(1.,1.)))
    dialog.launch_roi()
    assert dialog.roi_running
    expected=process(full.source,editor.settings())
    with patch.object(recalculate,'rebuild',wraps=recalculate.rebuild) as rebuild:
        dialog.roi_button.click()
        idle()
        assert rebuild.call_count==1
    assert dialog.roi_pipeline is None and not dialog.roi_outline.isVisible() and not dialog.roi_overlay.isVisible()
    assert abs(dialog.view.transform().m11()-full_zoom)<.005
    assert dialog.view.mapToScene(dialog.view.viewport().rect()).boundingRect().contains(dialog.view.sceneRect())
    np.testing.assert_array_equal(dialog.last_output,expected)
    palette=dialog.canvas.add_module('palette_native')
    idle()
    dialog.roi_button.click()
    assert dialog.roi_button.isChecked()
    dialog.open_roi((.2,.1,.24,.8))
    idle()
    assert dialog.roi_overlay.isVisible(),dialog.roi_label.text()
    dialog.editors[palette.key].controls['gains'][0].setValue(1.2)
    idle()
    snap=dialog.snapshot()
    from threading import Event
    fresh=recalculate.rebuild(dialog.pipeline,snap,{},Event(),lambda _:None)[2]['output']
    with patch.object(recalculate,'rebuild',wraps=recalculate.rebuild) as rebuild:
        dialog.roi_button.click()
        idle()
        assert rebuild.call_count==1
    np.testing.assert_array_equal(dialog.last_output,fresh)
    star=dialog.canvas.add_module('separate_stars')
    dialog.timer.stop();dialog.pending=False
    dialog.roi_button.click()
    assert dialog.roi_button.isChecked()
    return 0
width,height=7200,160
xx=np.linspace(.01,.7,width,dtype='float32')
yy=np.linspace(.02,.22,height,dtype='float32')
fixture=np.empty((height,width,3),dtype='float32')
fixture[...,0]=xx
fixture[...,1]=yy[:,None]
fixture[...,2]=(xx+yy[:,None])/2
host.get_image=lambda:fixture
with patch.object(ChainDialog,'exec',new=test_roi),patch.object(QMessageBox,'critical',side_effect=AssertionError):
    launcher['run'](host)

"""
    subprocess.run([sys.executable, '-I', '-B', '-c', script, str(tmp_path/'lumerys_rc9')],
                   cwd=tmp_path, env=dict(os.environ, QT_QPA_PLATFORM='offscreen'), check=True)
