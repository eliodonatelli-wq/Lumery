import numpy as np
import pytest
from lumerys_shared_masks.chain_state import (
    Geometry, MaskDocument, MaskNodeSettings, TILE, encode_tiles,
    geometry_key, prepare, project_corrections,
)


def test_brush_crosses_rectangle_and_tile_boundaries():
    size = TILE+81
    rgb = np.full((size,size,3), .35, dtype=np.float32)
    parent = Geometry((size,size),(0,0),'original')
    initial = MaskNodeSettings()
    doc = MaskDocument(rgb,initial.automatic,parent)
    for mode, level in [('exclude',1),('paint',.6)]:
        doc.begin_stroke(mode,15,.4,level)
        doc.stroke_to(6,TILE-7)
        doc.stroke_to(size-3,TILE+8)
        doc.end_stroke()
    settings = MaskNodeSettings(geometry=geometry_key(parent),corrections=encode_tiles(doc))
    box = 13,19,size-11,size-7
    x,y,r,b = box
    crop = rgb[y:b,x:r]
    dest = Geometry(crop.shape[:2],(0,0),'private')
    actual = prepare(crop,project_corrections(settings,parent,box,dest),dest)
    baseline = doc.final().copy()
    np.testing.assert_array_equal(actual.final(),baseline[y:b,x:r])
    np.testing.assert_array_equal(prepare(rgb,settings,parent).final(),baseline)
    with pytest.raises(ValueError, match='different source'):
        project_corrections(settings,Geometry(parent.shape,(0,0),'foreign'),box,dest)
