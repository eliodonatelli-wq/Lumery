"""Independent Multichannel Stretch inspector."""
from lumerys_core.slider_ui import SliderReset, CompactNumber, PercentNumber
from dataclasses import replace
import math

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QScrollArea, QSlider, QTabWidget, QVBoxLayout, QWidget,
)

from .curve_scale import scale_selector, display_level
from . import hybrid_stretch as engine

COLORS = ('#ee776d', '#67d6d1', '#eab969')



from .instrument_style import InstrumentDialog
from .multichannel_stretch import Settings
from .channel_snapshots import NAMES, PATHS, capture, references

def limit_transition(sky, sigma, p, name, decimals):
    """Round an invalid edit inward on the spin box grid, keeping its peers exact."""
    protection = sigma * p.protection
    if name == 'protection' or not 0 < sky - protection < sky + protection < 1:
        return None
    floor = sky + protection - 1e-14
    scale = 10 ** decimals
    if name == 'center':
        low, high = floor + p.width / 2, 1 - p.width / 2
    else:
        low, high = 1 / scale, 2 * min(p.center - floor, 1 - p.center)
    first, last = math.ceil(low * scale), math.floor(high * scale)
    tick = round(getattr(p, name) * scale)
    for candidate in (min(max(tick, first), last), first + 1 if tick < first else last - 1):
        if first <= candidate <= last:
            result = replace(p, **{name: candidate / scale})
            if engine.transition_valid(sky, sigma, result):
                return result
    return None


class NumericSlider(QWidget):
    changed = pyqtSignal()

    def __init__(self, lower, upper, step, default=0., *, percent=False):
        super().__init__()
        self.lo, self.hi = lower, upper
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100000)
        self.number = PercentNumber() if percent else CompactNumber()
        if not percent: self.number.setDecimals(9 if step < .001 else 3)
        self.number.setRange(lower, upper)
        self.number.setSingleStep(step)
        self.number.setKeyboardTracking(False)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.number)
        self.slider.valueChanged.connect(self._from_slider)
        self.number.valueChanged.connect(self._from_number)
        SliderReset(self.slider, lambda: self.number.setValue(default))
        self.value = lower

    def _from_slider(self, tick):
        self.number.setValue(self.lo + (self.hi - self.lo) * tick / 100000)

    def _from_number(self, value):
        self.set_value(value)
        self.changed.emit()

    def set_value(self, value):
        self.value = float(value)
        tick = round((self.value - self.lo) * 100000 / (self.hi - self.lo))
        for widget, val in ((self.slider, tick), (self.number, self.value)):
            old = widget.blockSignals(True)
            widget.setValue(val)
            widget.blockSignals(old)


class CurvePlot(QWidget):
    logarithmic = False
    def __init__(self):
        super().__init__()
        self.lines = ()
        self.setMinimumSize(320, 180)

    def set_lines(self, lines):
        self.lines = lines
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor('#101925'))
        left, top, right, bottom = 38, 29, self.width() - 13, self.height() - 29
        p.setPen(QColor('#aeb7c6'))
        p.drawText(12, 19, 'Stretch curves')
        p.drawText(11, top + 8, '1')
        p.drawText(11, bottom, '0')
        p.drawText(left, bottom + 19, '0')
        p.drawText(right - 6, bottom + 19, '1')
        p.setPen(QColor('#3b4554'))
        p.drawLine(left, bottom, right, bottom)
        p.drawLine(left, top, left, bottom)
        for index, (name, ys) in enumerate(self.lines):
            color = QColor(COLORS[index])
            p.setPen(QPen(color, 2))
            p.drawText(left + 115 + index * 51, 19, name)
            path = QPainterPath()
            for i, y in enumerate(ys):
                x = left + (right - left) * display_level(i / (len(ys) - 1), self.logarithmic)
                v = bottom - (bottom - top) * display_level(float(y), self.logarithmic)
                if i == 0:
                    path.moveTo(x, v)
                else:
                    path.lineTo(x, v)
            p.drawPath(path)


class MultichannelEditor(InstrumentDialog):
    kind = 'multichannel_stretch'

    def __init__(self, owner, key, title):
        super().__init__(owner, Qt.WindowType.Tool)
        self.owner, self.key = owner, key
        self.loading = True
        self.channel_refs = ()
        self.overrides = (None,) * 3
        self.data = None
        self.setWindowTitle(title)
        self.resize(690, 650)
        root = QVBoxLayout(self)
        self.bypass = QCheckBox('Bypass')
        self.bypass.toggled.connect(owner.schedule)
        root.addWidget(self.bypass)
        source = QFormLayout()
        self.source = QComboBox()
        self.source.addItem('Linear RGB from the chain', 'rgb_estimate')
        self.source.addItem('Registered linear gas images', 'fits_channels')
        self.source.currentIndexChanged.connect(self.source_changed)
        source.addRow('Source', self.source)
        self.external = QWidget()
        form = QFormLayout(self.external)
        self.paths = []
        for i, label in enumerate(('Hα', 'OIII', 'SII (optional)')):
            row = QHBoxLayout()
            line = QLineEdit()
            line.editingFinished.connect(lambda index=i: self.file_changed(index))
            self.paths.append(line)
            row.addWidget(line, 1)
            for name, action in (('FITS…', self.browse), ('Open image…', self.document)):
                button = QPushButton(name)
                button.clicked.connect(lambda _, index=i, f=action: f(index))
                row.addWidget(button)
            form.addRow(label, row)
        self.alignment = QCheckBox('Confirm mono images are registered to the chain image')
        self.alignment.toggled.connect(self.changed)
        form.addRow(self.alignment)
        source.addRow(self.external)
        self.synthesis = QCheckBox("Synthesize SII when missing")
        self.synthesis.toggled.connect(self.source_changed)
        source.addRow(self.synthesis)
        self.contrast = NumericSlider(0., 1., .01, percent=True)
        self.contrast.setToolTip('Applies to the composed RGB and its export. Direct Palette Studio input and mono exports use the original gas planes. Requires a reliable sky estimate.')
        self.contrast.changed.connect(self.changed)
        source.addRow('Final luminance contrast (RGB)', self.contrast)
        root.addLayout(source)

        actions = QHBoxLayout()
        auto = QPushButton('Auto')
        auto.clicked.connect(self.auto)
        reset = QPushButton('Reset settings')
        reset.clicked.connect(self.reset)
        self.composition = QLabel()
        actions.addWidget(auto)
        actions.addWidget(reset)
        actions.addWidget(self.composition, 1)
        root.addLayout(actions)

        self.status = QLabel()
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        self.advanced = QGroupBox('Advanced gas controls')
        self.advanced.setCheckable(True)
        self.advanced.setChecked(False)
        layout = QVBoxLayout(self.advanced)
        self.panel = QWidget()
        inner = QVBoxLayout(self.panel)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.panel)
        scroll.setMaximumHeight(420)
        layout.addWidget(scroll)
        scroll.hide()
        self.advanced.toggled.connect(scroll.setVisible)
        self.gases = QTabWidget()
        inner.addWidget(self.gases)
        self.fields = []
        specs = (('Weak GHS', 0., 14., .1), ('Bright GHS', 0., 14., .1),
                 ('Transition center', 0., 1., .00001), ('Transition width', 0., 1., .00001),
                 ('Sky protection (σ)', 0., 50., .1))
        for index, name in enumerate(engine.GASES):
            page = QWidget()
            form = QFormLayout(page)
            controls = []
            for position, (label, lo, hi, step) in enumerate(specs):
                parameter = ("weak", "bright", "center", "width", "protection")[position]
                field = NumericSlider(lo, hi, step, getattr(engine.INITIAL, parameter))
                field.changed.connect(lambda i=index, j=position: self.manual(i, j))
                form.addRow(label, field)
                controls.append(field)
            self.fields.append(controls)
            auto = QPushButton('Auto ' + name)
            auto.clicked.connect(lambda _, i=index: self.auto_gas(i))
            form.addRow(auto)
            self.gases.addTab(page, name)
        self.plot = CurvePlot()
        inner.addWidget(self.plot)
        inner.addWidget(scale_selector(self.plot))
        root.addWidget(self.advanced)
        source_mode = 'fits_channels' if owner.pipeline.source.ndim==2 else 'rgb_estimate'
        self.restore(Settings(source=source_mode))

    def settings(self):
        external = self.source.currentData() == 'fits_channels'
        paths = tuple(line.text().strip() for line in self.paths) if external else ('',)*3
        return Settings(self.source.currentData(), *paths, self.channel_refs if external else (),
                        self.alignment.isChecked() if external else False, self.overrides, self.synthesis.isChecked(),
                        self.contrast.value)

    def restore(self, settings):
        self.loading = True
        self.source.setCurrentIndex(self.source.findData(settings.source))
        self.channel_refs = settings.channel_snapshots
        self.overrides = settings.parameters
        self.contrast.set_value(settings.luminance_contrast)
        self.synthesis.setChecked(settings.synthesize_missing_sii)
        self.alignment.setChecked(settings.alignment_confirmed)
        for line, value in zip(self.paths,(settings.ha_path,settings.oiii_path,settings.sii_path)):
            line.setText(value)
        self.data = None
        self.plot.set_lines(())
        self.write_values(())
        self.loading = False
        self.source_changed(schedule=False)

    def source_changed(self, *_, schedule=True):
        if self.loading:
            return
        self.external.setVisible(self.source.currentData()=='fits_channels')
        refs = {r[0]:r[3] for r in self.channel_refs}
        for name,line in zip(NAMES,self.paths):
            line.setPlaceholderText(refs.get(name,''))
        native = self.settings().native()
        count = 3 if native.has_sii() else 2
        self.composition.setText('SHO · Hα, OIII, SII' if count == 3 else 'HOO · Hα, OIII')
        if native.synthetic:
            self.composition.setText("SHO · Hα, OIII, synthetic SII")
        self.gases.setTabVisible(2,count == 3)
        self.data = None
        self.plot.set_lines(())
        self.status.setText('Auto estimates sky and stretch on the native gas planes.')
        if schedule:
            self.changed()

    def browse(self, i):
        source, _ = QFileDialog.getOpenFileName(self, 'Registered monochrome FITS', '', 'FITS (*.fits *.fit *.fts)')
        if source:
            self.paths[i].setText(source)
            self.file_changed(i)

    def file_changed(self, i):
        self.channel_refs = tuple(ref for ref in self.channel_refs if ref[0]!=NAMES[i])
        self.alignment.setChecked(False)
        self.source_changed()

    def document(self, i):
        from .channel_selector import ChannelSelector

        pipeline = self.owner.pipeline
        dialog = ChannelSelector(self, self.owner.host, pipeline.source.shape[:2])
        if dialog.exec()!=QDialog.DialogCode.Accepted:
            return
        try:
            frames = capture(self.owner.host, {NAMES[i]:dialog.uid},pipeline.source.shape[:2])
        except (ValueError,TypeError,RuntimeError) as exc:
            QMessageBox.warning(self,'Open mono image',str(exc))
            return
        pipeline.channel_frames.update(frames)
        self.channel_refs = tuple(r for r in self.channel_refs if r[0]!=NAMES[i]) + references(frames)
        self.paths[i].clear()
        self.alignment.setChecked(False)
        self.source_changed()
        if not self.owner.busy:
            retained = {ref[1] for editor in self.owner.editors.values()
                        for ref in getattr(editor, 'channel_refs', ())}
            shown = (self.owner.displayed or {}).get('snapshot', {})
            for module in shown.get('graph_modules', shown.get('modules', ())):
                retained.update(ref[1] for ref in getattr(module['settings'], 'channel_snapshots', ()))
            for token in set(pipeline.channel_frames) - retained:
                pipeline.channel_frames.pop(token)

    def write_values(self, suggestions):
        for i,controls in enumerate(self.fields):
            p = self.overrides[i] or (suggestions[i] if i<len(suggestions) else None) or engine.INITIAL
            for control,value in zip(controls,(p.weak,p.bright,p.center,p.width,p.protection)):
                control.set_value(value)

    def changed(self, *_):
        if not self.loading:
            self.owner.schedule()

    def auto(self):
        self.overrides = (None,) * 3
        self.write_values(self.data['suggestions'] if self.data else ())
        index = self.owner.point.findData(self.key)
        if index>=0 and self.owner.point.currentData()!='output':
            self.owner.point.setCurrentIndex(index)
        self.changed()

    def auto_gas(self, index):
        self.overrides = tuple(None if i==index else p for i,p in enumerate(self.overrides))
        self.write_values(self.data['suggestions'] if self.data else ())
        self.changed()

    def reset(self):
        self.contrast.set_value(0.)
        self.overrides = (engine.INITIAL,) * 3
        self.write_values(())
        self.changed()

    def manual(self, index, position):
        fields = self.fields[index]
        p = engine.Parameters(*(field.value for field in fields))
        data = self.data
        if data and data['anchored'] and position in (2, 3, 4):
            sky, sigma = data['sky'], data['sigma']
            if not engine.transition_valid(sky, sigma, p) or not 0 < sky - sigma*p.protection < sky + sigma*p.protection < 1:
                field = fields[position]
                previous = self.overrides[index] or data['suggestions'][index] or engine.INITIAL
                name = ('center', 'width', 'protection')[position - 2]
                limited = limit_transition(sky, sigma, p, name, field.number.decimals())
                if limited is None:
                    field.set_value(getattr(previous, name))
                    self.status.setText('Edit rejected: no valid interval for this setting. Check the transition and sky protection.')
                    return
                p = limited
                field.set_value(getattr(p, name))
                self.status.setText('Transition stopped at the valid limit for this gas.')
        self.overrides = tuple(p if i==index else value for i,value in enumerate(self.overrides))
        self.changed()

    def update_diagnostics(self, data):
        if 'curves' not in data:
            return
        self.data = data
        self.status.setText(data['message'])
        self.write_values(data['suggestions'])
        for controls in self.fields:
            for i,control in enumerate(controls):
                control.setEnabled(data['anchored'] or i==1)
        self.plot.set_lines(tuple(zip(engine.GASES, data['curves'])))
