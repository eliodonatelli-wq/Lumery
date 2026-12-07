"""Gas channel colours for the shared tone curve editor."""
from .curve_graph import CurveGraph
from .tone_curve import IDENTITY


class GasCurveGraph(CurveGraph):
    colors = ('#ff6969', '#56ded8', '#ffdf87')
    caption = 'Signal input → output'

    def __init__(self):
        super().__init__()
        self.references = [IDENTITY] * len(self.colors)
