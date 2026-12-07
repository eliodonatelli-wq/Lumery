"""Display coordinates for normalized signal plots."""
import numpy as np
from PyQt6.QtWidgets import QComboBox

LOG_RANGE = np.log1p(1000.0)


def display_level(value, logarithmic):
    return np.log1p(1000 * np.maximum(value, 0)) / LOG_RANGE if logarithmic else value


def signal_level(value, logarithmic):
    return np.expm1(value * LOG_RANGE) / 1000 if logarithmic else value


def scale_selector(graph):
    selector = QComboBox()
    selector.addItems(('Linear axes', 'Logarithmic axes'))
    selector.setToolTip('Changes the graph axes only.')
    def select(index):
        graph.logarithmic = bool(index)
        graph.update()
    selector.currentIndexChanged.connect(select)
    return selector
