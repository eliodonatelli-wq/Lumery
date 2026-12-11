"""Original Color Mixer & Tone 12.4 controls; chain owns image and exports."""
import json
from pathlib import Path
from PyQt6.QtGui import QColor
from .instrument_style import InstrumentDialog
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QComboBox,QCheckBox,QGroupBox,QScrollArea,QWidget,QTabWidget,QColorDialog,QFileDialog,QMessageBox
from .vendor.nebula.mixer import ColorGroup,ToneGroup,SliderRow,COLOR_RANGES,COLOR_NAMES,SLIDER_COLORS,DEFAULT_PRESETS,STUDIO_STYLE,ColorMixerToneDialog
from .nebula_settings import ColorSettings,canonical,chromatic_defaults
class ColorEditor(InstrumentDialog):
    kind='colors'
    def __init__(self,owner,settings,title):
        super().__init__(owner,Qt.WindowType.Tool);self.owner=owner
        self.setWindowTitle(title+' · 12.4');self.setModal(False);self.resize(560,700);self.setStyleSheet(STUDIO_STYLE)
        root=QVBoxLayout(self);root.addWidget(QLabel('NEBULA / COLORS & TONE'))
        self.bypass=QCheckBox('Bypass');self.bypass.toggled.connect(owner.schedule);root.addWidget(self.bypass)
        self.presets=json.loads(json.dumps(DEFAULT_PRESETS));row=QHBoxLayout();self.preset_combo=QComboBox();self.preset_combo.addItems(self.presets);row.addWidget(self.preset_combo,1)
        for label,slot in [('Save preset',self._save_preset),('Load',self._load_preset)]:
            button=QPushButton(label);button.clicked.connect(slot);row.addWidget(button)
        root.addLayout(row);self.tabs=QTabWidget();root.addWidget(self.tabs,1)
        def page(name, description):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            content = QWidget()
            layout = QVBoxLayout(content)
            layout.setContentsMargins(16, 18, 16, 18)
            layout.setSpacing(14)
            note = QLabel(description)
            note.setObjectName('Muted')
            note.setWordWrap(True)
            layout.addWidget(note)
            scroll.setWidget(content)
            self.tabs.addTab(scroll, name)
            return layout
        color = page('Colors', 'Adjust individual color ranges. Selections are feathered and exclude grays.')
        self.reference = QComboBox()
        self.reference.addItem('Original colors', 'original')
        self.reference.addItem('Modified colors', 'modified')
        self.reference.setToolTip('Choose which colors define the selection, without changing where the adjustment is applied.')
        self.reference.currentIndexChanged.connect(self._reference_changed)
        color.addWidget(self.reference)
        replace = QGroupBox('Replace Color')
        replace_layout = QVBoxLayout(replace)
        swatches = QHBoxLayout()
        self.pick_button = QPushButton('Sample source')
        self.pick_button.setCheckable(True)
        self.pick_button.toggled.connect(lambda enabled: owner.arm_color_picker(self, enabled))
        self.source_swatch = QLabel('No sample')
        self.destination_button = QPushButton('Choose destination…')
        self.destination_button.clicked.connect(self._choose_destination)
        for widget in (self.pick_button,self.source_swatch,self.destination_button):
            swatches.addWidget(widget)
        replace_layout.addLayout(swatches)
        self.ch_rows = {}
        for key,label,lo,hi,initial in (
                ('left','Range left',1,179,24), ('right','Range right',1,179,24),
                ('intensity','Intensity',0,100,0)):
            row = SliderRow(label, QColor(153,185,225), lo,hi,1,initial,on_change=self._schedule)
            replace_layout.addLayout(row)
            self.ch_rows[key] = row
        color.addWidget(replace)
        self.source_color = None
        self.target_color = [1., .5, 0.]
        self.color_groups = {}
        for key in COLOR_RANGES:
            group = ColorGroup(COLOR_NAMES[key], key, on_change=self._schedule)
            group.setToolTip('Hue: ±30° HSV. Multiplicative saturation. Brightness: ±1 stop.')
            self.color_groups[key] = group
            color.addWidget(group)
        color.addStretch(1)
        tone = page('Tone', 'Positive values brighten, negative values darken, including Blacks.')
        self.tone_group = ToneGroup('Tone and contrast', on_change=self._schedule)
        self.tone_group.setToolTip('Protection reduces tone adjustments; it does not affect the Color Mixer.')
        tone.addWidget(self.tone_group)
        wb = QGroupBox('White balance')
        wb_layout = QVBoxLayout(wb)
        for key, label, tip in (
                ('temperature','Temperature','Left: blue · Right: warm'),
                ('tint','Tint','Left: green · Right: magenta')):
            row = SliderRow(label, QColor(190,190,224), -100,100,1,0,on_change=self._schedule)
            row.spin.setToolTip(tip)
            wb_layout.addLayout(row)
            self.ch_rows[key] = row
        tone.addWidget(wb)
        note = QLabel('Protection reduces adjustments in highlights and shadows. On its own it does not change the image.')
        note.setObjectName('Muted')
        note.setWordWrap(True)
        tone.addWidget(note)
        tone.addStretch(1)
        global_page = page('Global', 'Saturation and brightness across the whole image, after individual color adjustments.')
        wb_group = ColorGroup('Global adjustments', 'white_black', on_change=self._schedule)
        self.color_groups['white_black'] = wb_group
        global_page.addWidget(wb_group)
        global_page.addStretch(1)
        primary_page = page('RGB primaries', 'Global mixer applied after Tone and Colors. Gain adjusts each channel; Mix adds the difference between the other two. This is not colorimetric calibration.')
        self.primary_rows = {}
        self.primary_groups = []
        for key, name in (('red', 'Red'), ('green', 'Green'), ('blue', 'Blue')):
            group = QGroupBox(name)
            layout = QVBoxLayout(group)
            for suffix, label in (('gain', 'Gain'), ('mix', 'Mix')):
                row = SliderRow(label, SLIDER_COLORS[key], -100, 100, 1, 0, on_change=self._schedule)
                self.primary_rows[key + '_' + suffix] = row
                layout.addLayout(row)
            self.primary_groups.append(group)
            primary_page.addWidget(group)
        note = QLabel('0 = no change. +50 Gain = channel ×1.5. These controls can tint grays and clip values to 0 or 1.')
        note.setWordWrap(True)
        note.setObjectName('Muted')
        primary_page.addWidget(note)
        reset_primary = QPushButton('Reset primaries only')
        reset_primary.clicked.connect(lambda: self._set_primary_params({}))
        primary_page.addWidget(reset_primary)
        primary_page.addStretch(1)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_change)
        note=QLabel('Normalized RGB 0–1 · no automatic stretch. Tone changes actual pixels. For linear images, GHS before Colors is usually more useful.');note.setWordWrap(True);root.addWidget(note)
        row=QHBoxLayout()
        for label,slot in [('Reset',self._reset_all),('Close',self.close)]:
            button=QPushButton(label);button.clicked.connect(slot);row.addWidget(button)
        root.addLayout(row);self.restore(settings)
    _set_primary_params=ColorMixerToneDialog._set_primary_params
    def _reference_changed(self, *_):
        if self.pick_button.isChecked():
            self.owner.schedule()
        else:
            self._schedule()
    def _update_swatches(self):
        def hex_color(rgb):
            return QColor.fromRgbF(*rgb).name()
        self.source_swatch.setText('No sample' if self.source_color is None else hex_color(self.source_color))
        self.source_swatch.setStyleSheet('' if self.source_color is None else
            f'background:{hex_color(self.source_color)}; color:white; padding: 3px;')
        self.destination_button.setStyleSheet(f'border-bottom: 4px solid {hex_color(self.target_color)};')
    def set_source(self, rgb):
        self.source_color = list(map(float,rgb))
        self._update_swatches()
        self._schedule()
    def _choose_destination(self):
        color = QColorDialog.getColor(QColor.fromRgbF(*self.target_color), self, 'Destination color')
        if color.isValid():
            self.target_color = list(color.getRgbF()[:3])
            self._update_swatches()
            self._schedule()
    def _get_params(self):
        data = ColorMixerToneDialog._get_params(self)
        data['chromatic'] = dict(reference=self.reference.currentData(),
                                 source=self.source_color,target=self.target_color,
                                 **{k:r.value() for k,r in self.ch_rows.items()})
        return data
    def _on_preset_change(self):
        name=self.preset_combo.currentText()
        if name in self.presets:self.restore(ColorSettings(canonical(self.presets[name])))
    def _reset_all(self):
        self.restore(ColorSettings())
    def _save_preset(self):
        filename,_=QFileDialog.getSaveFileName(self,'Save preset','preset.json','JSON Files (*.json)')
        if not filename:return
        try:
            path=Path(filename)
            if path.suffix.lower()!='.json':path=path.with_name(path.name+'.json')
            preset=self.settings().values()
            path.write_text(json.dumps({path.stem:preset},indent=2,allow_nan=False))
            self.presets[path.stem]=preset
            if self.preset_combo.findText(path.stem)<0:self.preset_combo.addItem(path.stem)
            self.preset_combo.setCurrentText(path.stem)
        except (ValueError,OSError) as exc:QMessageBox.warning(self,'Save preset',str(exc))
    def _load_preset(self):
        filename,_=QFileDialog.getOpenFileName(self,'Load preset','','JSON Files (*.json)')
        if not filename:return
        try:
            data=json.loads(Path(filename).read_text())
            if not isinstance(data,dict) or not 1<=len(data)<=200:
                raise ValueError('Expected a dictionary of named presets')
            clean={name:ColorSettings(canonical(params)).values() for name,params in data.items()}
            previous=self.preset_combo.blockSignals(True)
            try:
                for name,params in clean.items():
                    self.presets[name]=params
                    if self.preset_combo.findText(name)<0:self.preset_combo.addItem(name)
                self.preset_combo.setCurrentText(next(iter(clean)))
            finally:self.preset_combo.blockSignals(previous)
            self._on_preset_change()
        except (TypeError,ValueError,OSError) as exc:QMessageBox.warning(self,'Load preset',str(exc))
    def _schedule(self,*args):self.owner.schedule()
    def settings(self):return ColorSettings(canonical(self._get_params()))
    def restore(self,settings):
        values=settings.values();self.tone_group.set_params(values['tone']);self._set_primary_params(values['primary'])
        for key,params in values['color'].items():self.color_groups[key].set_params(params)
        ch=values.get('chromatic',chromatic_defaults())
        self.reference.setCurrentIndex(self.reference.findData(ch['reference']))
        self.source_color,self.target_color=ch['source'],ch['target']
        for key,row in self.ch_rows.items():row.spin.setValue(ch[key])
        self._update_swatches()
        self._schedule()
