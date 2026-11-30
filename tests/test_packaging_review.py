"""Independent real-pixel checks for accepted promotional wording."""
import copy
import shutil
import subprocess
from pathlib import Path
import pytest

from workbench import finishing as f, finishing_packaging, packaging_render, voiced_render, service
from test_finishing import case, body
from test_finishing_packaging import image, enabled

FFMPEG = Path(r'F:\视频素材\素材库引擎\tools\ffmpeg\bin\ffmpeg.exe')


def _mask(root, texts):
    root.mkdir()
    font = voiced_render.thai_font()
    shutil.copyfile(font['path'], root/'ThaiFont.ttf')
    package = {'enabled': True, 'texts': texts, 'images': [],
               'resolved': copy.deepcopy(finishing_packaging.LAYOUT)}
    def execute(args):
        return subprocess.run([str(x) for x in args], cwd=root, capture_output=True,
                              check=True, timeout=30).stdout
    path = packaging_render.make_layer(root, package, font, FFMPEG, execute)
    rgba = execute([FFMPEG, '-v', 'error', '-i', path, '-f', 'rawvideo', '-pix_fmt', 'rgba', '-'])
    return {index for index, alpha in enumerate(rgba[3::4]) if alpha > 10}


def test_overlapping_offer_is_rejected_before_saving(case, image, tmp_path):
    # Codepoint count alone misses Thai shaping/line wrapping. The final renderer
    # must reject this before it becomes a saved production or product template.
    long_offer = 'ส่วนลด 50 บาท ' * 6
    assert len(long_offer.strip()) <= 90
    first = _mask(tmp_path/'first', [long_offer.strip(), '', ''])
    second = _mask(tmp_path/'second', ['', finishing_packaging.TEXTS[1], ''])
    overlap = first & second
    assert overlap
    with pytest.raises(service.DomainError, match='过长'):
        packaging_render.validate_text_layout([long_offer.strip(), *finishing_packaging.TEXTS[1:]],
                                             finishing_packaging.LAYOUT, FFMPEG)
    value = f.get('p', 'product', include_music=False)
    package = enabled(value, image) | {'texts': [long_offer.strip(), *finishing_packaging.TEXTS[1:]]}
    with pytest.raises(service.DomainError, match='过长'):
        f.save('p', 'product', body(value, packaging=package, style=value['style'] | {'margin_v': 480}))
    assert not (case.root/'finishing.json').exists()
