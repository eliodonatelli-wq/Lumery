import threading
import time
import numpy as np
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from lumerys_core.color_runtime import process, balance_white, replace_color, native_range
from lumerys_core.nebula_settings import ColorSettings, canonical, chromatic_defaults
from lumerys_core.vendor.nebula import mixer
from lumerys_core.ui import ChainDialog
from types import SimpleNamespace


def sample(h):
    h = np.asarray(h, np.float32)[None, :] / 360
    return mixer._hsv_to_rgb(h,np.full_like(h,.65),np.full_like(h,.55))


def test_reference_and_preserve():
    image=sample([0,44,220,358,5,21,345])
    values=ColorSettings().values()
    values['chromatic']=dict(chromatic_defaults(),source=image[0,0].tolist(),
        target=sample([45])[0,0].tolist(),left=25,right=10,intensity=100)
    out=process(image,values)
    np.testing.assert_allclose(mixer._luminance(out),mixer._luminance(image),atol=2e-7)
    np.testing.assert_array_equal(out[:,[1,2,5]],image[:,[1,2,5]])
    assert not np.array_equal(out[:,[0,3,4,6]],image[:,[0,3,4,6]])
    values['color']['orange']['lum']=30
    original=process(image,values)
    values['chromatic']['reference']='modified'
    modified=process(image,values)
    assert mixer._luminance(modified)[0,0] > mixer._luminance(original)[0,0] + .02
    np.testing.assert_allclose(modified[0,1],original[0,1],atol=1e-6)


def test_balance_and_legacy():
    gray=np.array([[[0.,0.,0.],[.25,.25,.25],[.8,.8,.8],[1,1,1]]],np.float32)
    for key in ('temperature','tint'):
        for amount in (-100,100):
            out=balance_white(gray,dict(chromatic_defaults(),**{key:amount}))
            np.testing.assert_allclose(mixer._luminance(out),mixer._luminance(gray),atol=3e-7)
            assert np.array_equal(out[0,0],gray[0,0])
            r,g,b=out[0,1]
            if key=='temperature': assert (r>b)==(amount>0)
            else: assert (g<(r+b)/2)==(amount>0)
    image=sample([0,44,220,358,5,21,345])
    for values in mixer.DEFAULT_PRESETS.values():
        reference=mixer._apply_all(image,mixer._compute_masks(image),values['tone'],values['color'],values['primary'])
        np.testing.assert_array_equal(process(image,values),reference)
    assert process(image,ColorSettings().values()) is image


def test_signed_roi_and_cache():
    image=np.tile(sample([0,45,210,355,4,21]),(4,1,1))*2.4-.18
    values=ColorSettings().values()
    ref=native_range(image)
    source=((image[0,0]-ref[0])/ref[1]).tolist()
    values['chromatic']=dict(chromatic_defaults(), source=source,
        intensity=60,temperature=10)
    cache={}
    out=process(image,values,cache=cache,working_range=ref)
    np.testing.assert_array_equal(out[:,2:],process(image[:,2:],values,working_range=ref))
    values['chromatic']['intensity']=25
    np.testing.assert_array_equal(process(image,values,cache=cache,working_range=ref),
                                  process(image,values,working_range=ref))
    assert ColorSettings(canonical(values)).values()==values


def test_canvas_picker_and_serialization():
    app=QApplication.instance() or QApplication([])
    img=np.tile(sample([0,45,210,355]),(40,20,1))
    dialog=ChainDialog(img,host=SimpleNamespace(log=lambda *_:None))
    dialog.show()
    dialog.state.setCurrentIndex(2)
    node=dialog.canvas.add_module('colors')
    ed=dialog.editors[node.key]
    ed.show()
    def settle():
        deadline=time.monotonic()+12
        while dialog.busy or dialog.pending or dialog.timer.isActive():
            assert time.monotonic()<deadline,dialog.status.text()
            app.processEvents()
            QTest.qWait(8)
    settle()
    ed.pick_button.setChecked(True)
    settle()
    assert dialog.displayed and not dialog.displayed.get('processing_error'),dialog.status.text()
    assert dialog.displayed['snapshot'].get('color_pick')==node.key
    dialog.pick_curve_point(0,0)
    assert not ed.pick_button.isChecked()
    np.testing.assert_allclose(ed.source_color,img[0,0])
    ed.ch_rows['intensity'].spin.setValue(60)
    ed.ch_rows['temperature'].spin.setValue(10)
    settle()
    assert dialog.displayed and not dialog.displayed.get('processing_error')
    assert not np.array_equal(dialog.displayed['output'],dialog.displayed['base'])
    project=dialog.pipeline.serial_project(dialog.snapshot())
    assert project['versions']['colors']=='12.5'
    assert dialog.pipeline.load_serial_project(project)['modules'][0]['settings']==ed.settings()
    ed._reset_all()
    assert ed.settings().values()==ColorSettings().values()
    settle()
    dialog.close()
