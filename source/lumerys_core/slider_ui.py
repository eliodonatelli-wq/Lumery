"""Shared presentation and per-parameter reset for numeric sliders."""
from PyQt6.QtCore import QEvent, QObject, QSignalBlocker, Qt
from PyQt6.QtWidgets import QDoubleSpinBox

STYLE = """
QSlider::groove:horizontal { height: 5px; background: #344156; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #62c9bc; border-radius: 2px; }
QSlider::handle:horizontal { width: 12px; margin: -5px 0; background: #e3fff8;
                             border: 1px solid #63cabc; border-radius: 6px; }
QSlider::handle:horizontal:disabled { background: #607086; }
"""


class SliderReset(QObject):
    def __init__(self, slider, reset):
        super().__init__(slider)
        self.reset = reset
        slider.setStyleSheet(STYLE)
        slider.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
            self.reset()
            return True
        return False


class CompactNumber(QDoubleSpinBox):
    def textFromValue(self, value):
        if self.decimals() > 16:
            return str(value).removesuffix(".0").replace(".", self.locale().decimalPoint())
        text = super().textFromValue(value)
        separator = self.locale().decimalPoint()
        return text.rstrip('0').rstrip(separator) if separator in text else text


class PercentNumber(QDoubleSpinBox):
    """Qt values and signals stay normalized. Only editable text uses percent."""
    def __init__(self):
        super().__init__()
        self.setDecimals(323)
        self.setRange(0, 1)
        self.setSingleStep(.01)
        self.setSuffix(' %')
        self.setKeyboardTracking(False)

    def textFromValue(self, value):
        from decimal import Decimal
        text = format(Decimal(str(value)).scaleb(2), 'f')
        if '.' in text:
            text = text.rstrip('0').rstrip('.')
        return text.replace('.', self.locale().decimalPoint())

    def stepBy(self, steps):
        from decimal import Decimal
        self.interpretText()
        target = Decimal(str(self.value())) + Decimal(steps).scaleb(-2)
        self.setValue(float(target))

    def valueFromText(self, text):
        from decimal import Decimal
        clean = text.removesuffix('%').strip().replace(self.locale().decimalPoint(), '.')
        try:
            return float(Decimal(clean).scaleb(-2))
        except ArithmeticError:
            return self.value()

    def validate(self, text, pos):
        from PyQt6.QtGui import QDoubleValidator
        validator = QDoubleValidator(0, 100, 323)
        validator.setLocale(self.locale())
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        clean = text.strip().removesuffix('%').strip()
        from PyQt6.QtCore import QLocale
        locale = self.locale()
        locale.setNumberOptions(locale.numberOptions() | QLocale.NumberOption.RejectGroupSeparator)
        validator.setLocale(locale)
        state = validator.validate(clean, min(pos, len(clean)))[0]
        return state, text, pos


def number_field(low, high, decimals, step, suffix=''):
    box = CompactNumber()
    box.setDecimals(decimals)
    box.setRange(low, high)
    box.setSingleStep(step)
    box.setSuffix(suffix)
    box.setKeyboardTracking(False)
    return box


def display_value(box, value):
    with QSignalBlocker(box):
        box.setValue(value)


def paired_field(slider, default, suffix='', *, decode=float, encode=round, decimals=0, step=1):
    box = number_field(decode(slider.minimum()), decode(slider.maximum()), decimals, step, suffix)
    def sync():
        display_value(box, decode(slider.value()))
    def edit(value):
        slider.setValue(encode(value))
        sync()
    slider.valueChanged.connect(sync)
    box.valueChanged.connect(edit)
    SliderReset(slider, lambda: edit(default))
    sync()
    return box
