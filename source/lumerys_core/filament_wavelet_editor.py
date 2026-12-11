from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QGridLayout, QLabel, QPushButton, QSlider,
                             QSpinBox, QVBoxLayout)
from .filament_wavelet import WaveletSettings
from .instrument_style import InstrumentDialog
from .slider_ui import SliderReset


class WaveletEditor(InstrumentDialog):
    kind = 'filament_wavelet'

    def __init__(self, owner, settings, title):
        super().__init__(owner, Qt.WindowType.Tool)
        self.owner = owner
        self._slider_spacing_applied = True  # Preserve one shared grid for all sliders.
        self.setWindowTitle(title)
        self.resize(570, 420)
        root = QVBoxLayout(self)
        self.bypass = QCheckBox('Bypass')
        self.bypass.toggled.connect(owner.schedule)
        root.addWidget(self.bypass)
        heading = QLabel('Wavelet detail · use on a starless image after Stretch.')
        heading.setWordWrap(True)
        root.addWidget(heading)
        self.spins = {}
        self.sliders = {}
        grid = QGridLayout()
        grid.setColumnStretch(1,1)
        grid.setVerticalSpacing(4)
        for i, band in enumerate(('fine','medium','large')):
            grid.addWidget(QLabel(band.title()),3*i,0,1,3)
            for j, (field, name, lo, hi, suffix) in enumerate((
                        (band, 'Intensity', 0, 100, ' %'),
                        (band+'_scale', 'Scale offset', -40, 40, ''))):
                row = 3*i+j+1
                grid.addWidget(QLabel(name), row, 0)
                slider = QSlider(Qt.Orientation.Horizontal)
                slider.setRange(lo, hi)
                spin = QSpinBox()
                spin.setRange(lo,hi); spin.setSuffix(suffix)
                spin.setToolTip('0 = default band width' if field.endswith('_scale') else '0 = no effect')
                self.spins[field] = spin
                self.sliders[field] = slider
                SliderReset(slider, lambda s=spin:s.setValue(0))
                slider.valueChanged.connect(spin.setValue)
                spin.valueChanged.connect(slider.setValue)
                spin.valueChanged.connect(owner.schedule)
                grid.addWidget(slider,row,1);grid.addWidget(spin,row,2)
        grid.setRowMinimumHeight(9,24)
        grid.addWidget(QLabel('Global mix'), 9, 0)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0,100)
        spin = QSpinBox()
        spin.setRange(0,100); spin.setSuffix(' %')
        spin.setToolTip('0% = original; 100% = full wavelet effect. Band settings are unchanged.')
        self.spins['mix'] = spin
        self.sliders['mix'] = slider
        SliderReset(slider, lambda:spin.setValue(100))
        slider.valueChanged.connect(spin.setValue)
        spin.valueChanged.connect(slider.setValue)
        spin.valueChanged.connect(owner.schedule)
        grid.addWidget(slider,9,1);grid.addWidget(spin,9,2)
        root.addLayout(grid)
        self.status = QLabel('Fine, Medium and Large corrections add together.')
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        reset = QPushButton('Reset')
        reset.clicked.connect(self.reset)
        root.addWidget(reset)
        self.restore(settings)

    def settings(self):
        return WaveletSettings(**{key:spin.value() for key,spin in self.spins.items()})

    def restore(self, settings):
        for key, spin in self.spins.items():
            spin.setValue(getattr(settings, key))

    def reset(self):
        self.restore(WaveletSettings())
        self.owner.schedule()

    def update_diagnostics(self, diagnostic):
        divisor = diagnostic.get('divisor',1)
        status = 'Preview 1/'+str(divisor)+' · check Full' if divisor != 1 else 'Full resolution'
        self.status.setText(f'{status} · {diagnostic.get("elapsed",0):.3f} s')
