"""Render category colors and check that state and geometry stay independent."""
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPainter, QColor
from PyQt6.QtWidgets import QApplication, QGraphicsScene

from lumerys_core.node_canvas import MODULE_CATALOG, Node, _NODE_CATEGORY_COLORS

BLUE, ORANGE, PURPLE, GRAY = '#417bb5', '#d99036', '#8c62b8', '#858b92'
GROUPS = {
    (BLUE,): 'stretch multichannel_stretch hdr_fusion',
    (PURPLE,): 'clahe',
    (GRAY,): 'masks freeze separate_stars recombine_stars',
    (BLUE, ORANGE): 'palette_native colors curves background_neutralization',
    (BLUE, PURPLE): 'filament_wavelet compressor syqon',
}
EXPECTED = {kind: colors for colors, kinds in GROUPS.items() for kind in kinds.split()}

def draw(node):
    image = QImage(271, 77, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    node.paint(painter, None)
    painter.end()
    return image

def test_registered_categories():
    assert len(MODULE_CATALOG) == 15
    assert EXPECTED == {k: tuple(c.lower() for c in colors) for k, colors in _NODE_CATEGORY_COLORS.items()}
    assert set(EXPECTED) == {k for k, _ in MODULE_CATALOG}

def test_render_category_colors_and_state():
    app = QApplication.instance() or QApplication([])
    scene = QGraphicsScene()
    for kind, colors in EXPECTED.items():
        node = Node(None, 'test', 'Test', kind=kind)
        scene.addItem(node)
        assert (node.rect().width(), node.rect().height()) == (270, 76)
        assert node.in_port.pos().x() == node.out_port.pos().x() == 135
        assert node.in_port.pos().y() == 0 and node.out_port.pos().y() == 76
        before = draw(node)
        for selected, status in [(True, 'ok'), (True, 'invalid')]:
            node.setSelected(selected)
            node.set_compatibility(node.requirement, status)
            image = draw(node)
            assert image.pixelColor(67, 5).name() == colors[0]
            assert image.pixelColor(202, 5).name() == colors[-1]
            assert image.pixelColor(134, 5).name() == colors[0]
            assert image.pixelColor(135, 5).name() == colors[-1]
            assert image.pixelColor(135, 0) != before.pixelColor(135, 0)
        node.set_bypass(True)
        assert draw(node).pixelColor(67,5).alpha() < before.pixelColor(67,5).alpha()
        scene.removeItem(node)


def test_text_contrast_on_category_tints():
    from PyQt6.QtCore import QRectF
    from lumerys_core.instrument_style import paint_metal
    from lumerys_core.node_canvas import _paint_node_category

    app = QApplication.instance() or QApplication([])
    rect = QRectF(0, 0, 270, 76)

    def luminance(color):
        values = [color.redF(), color.greenF(), color.blueF()]
        return sum(k * (v / 12.92 if v <= .04045 else ((v + .055) / 1.055)**2.4)
                   for k, v in zip((.2126, .7152, .0722), values))

    for foreground, right, top, bottom in [('#e1e8f3', 256, 17, 40), ('#adbdc5', 174, 43, 63)]:
        worst = 100
        for colors in set(EXPECTED.values()):
            image = QImage(270, 76, QImage.Format.Format_RGB32)
            image.fill(QColor('black'))
            painter = QPainter(image)
            paint_metal(painter, rect, 'node', 5)
            _paint_node_category(painter, rect, colors)
            painter.end()
            bright = luminance(QColor(foreground))
            worst = min(worst, min((bright+.05) / (luminance(image.pixelColor(x,y))+.05)
                                   for x in range(64,right) for y in range(top,bottom)))
        print(f'{foreground}: minimum contrast {worst:.2f}:1')
        assert worst >= 4.5
