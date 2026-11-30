"""A shared, pixel-identical product/offer layer for the browser and MP4.

Original product artwork is never redrawn. The transparent full-frame layer is
rendered by the existing FFmpeg/libass installation and contains no platform UI.
"""
import re
import shutil
import json
import threading
import tempfile
import subprocess
import hashlib
from pathlib import Path

from . import service, voiced_render

RENDER_VERSION='ffmpeg-libass-product-layer-v1'
_PREVIEW_LOCK=threading.Lock()
_TEXT_CHECKS={}


def _text(value):
    return str(value).replace('\\', '／').replace('{', '（').replace('}', '）').replace('\r', '').replace('\n', r'\N')


def _offer(value):
    # Only the approved offer has a known, meaningful line break. Other wording
    # keeps its explicit breaks; libass can wrap at Thai glyph boundaries.
    return value.replace('ซื้อ 2 ขวด ถูกกว่าเดิม', 'ซื้อ 2 ขวด\nถูกกว่าเดิม')


def make_layer(root, packaging, font, ffmpeg, execute):
    root = Path(root)
    layout = packaging['resolved']
    if (layout['width'], layout['height']) != (720, 1280):
        raise service.DomainError('商品包装画幅无效', 409)
    header = ('[Script Info]\nScriptType: v4.00+\nPlayResX: 720\nPlayResY: 1280\n'
              'WrapStyle: 0\nScaledBorderAndShadow: yes\n[V4+ Styles]\n'
              'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n')
    # Thai shaping and combining marks are handled by libass with the verified font.
    header += f'Style: Offer,{font["name"]},48,&H0000DFFF,&H000000FF,&H00C95600,&H90000000,-1,0,0,0,100,100,0,0,1,3,1,8,36,136,180,1\n'
    header += '[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
    texts = packaging['texts']
    top, bottom = layout['top_text_rect'], layout['bottom_text_rect']
    top_size, bottom_size = layout.get('top_font_size', 48), layout.get('bottom_font_size', 40)
    step = layout.get('top_line_step', 64)
    events = []
    for idx, value in enumerate(texts[:2]):
        x, y = top['x'] + top['w']/2, top['y'] + idx * step
        outline = f'\\bord{layout["top_outline"]}' if 'top_outline' in layout else ''
        events.append(f'Dialogue: 0,0:00:00.00,0:00:01.00,Offer,,{top["x"]},{720-top["x"]-top["w"]},0,,{{\\an8\\pos({x},{y})\\fs{top_size}{outline}}}{_text(value)}\n')
    x, y = bottom['x'] + bottom['w']/2, bottom['y']
    outline = f'\\bord{layout["bottom_outline"]}' if 'bottom_outline' in layout else ''
    events.append(f'Dialogue: 0,0:00:00.00,0:00:01.00,Offer,,{bottom["x"]},{720-bottom["x"]-bottom["w"]},0,,{{\\an8\\pos({x},{y})\\fs{bottom_size}{outline}}}{_text(_offer(texts[2]))}\n')
    (root/'packaging.ass').write_text(header+''.join(events), encoding='utf-8')
    args = [str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
            '-f', 'lavfi', '-i', 'color=c=black@0:s=720x1280:r=1:d=1,format=rgba']
    images = packaging.get('images', [])
    chains = ['[0:v]format=rgba[base0]']
    for index, item in enumerate(images):
        name = item['file']
        if not re.fullmatch(r'packaging-image-[a-zA-Z0-9_-]+\.(?:png|jpg|jpeg)', name):
            raise service.DomainError('冻结商品图片名称无效', 409)
        source = root/name
        if service.file_hash(source) != item['sha256']:
            raise service.DomainError('冻结商品图片发生变化', 409)
        args += ['-i', str(source)]
        rect = layout['image_rects'][index]
        chains.append(f'[{index+1}:v]scale={rect["w"]}:{rect["h"]}:force_original_aspect_ratio=decrease,format=rgba[img{index}]')
        chains.append(f'[base{index}][img{index}]overlay=x={rect["x"]}+({rect["w"]}-overlay_w)/2:y={rect["y"]}+({rect["h"]}-overlay_h)/2:format=auto[base{index+1}]')
    chains.append(f'[base{len(images)}]ass=filename=packaging.ass:fontsdir=.:alpha=1,format=rgba[out]')
    output = root/'packaging-overlay.png'
    temporary = root/'packaging-overlay.partial.png'
    args += ['-filter_complex', ';'.join(chains), '-map', '[out]', '-frames:v', '1', '-threads', '1', '-update', '1', str(temporary)]
    execute(args)
    temporary.replace(output)
    return output


def validate_text_layout(texts, layout, ffmpeg):
    """Reject actual rendered overflow; never clip Thai glyphs or shrink silently."""
    font=voiced_render.thai_font()
    key=hashlib.sha256(service.json_text([RENDER_VERSION,font['sha256'],texts,layout]).encode('utf-8')).hexdigest()
    if key in _TEXT_CHECKS:
        return
    top,bottom=layout['top_text_rect'],layout['bottom_text_rect']
    step=layout.get('top_line_step',64)
    boxes=[(top['x']-4,top['y']-4,top['x']+top['w']+4,top['y']+step),
           (top['x']-4,top['y']+step-4,top['x']+top['w']+4,top['y']+top['h']+4),
           (bottom['x']-4,bottom['y']-4,bottom['x']+bottom['w']+4,bottom['y']+bottom['h']+4)]
    flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
    with tempfile.TemporaryDirectory(prefix='workbench-packaging-text-') as scratch:
        root=Path(scratch);shutil.copyfile(font['path'],root/'ThaiFont.ttf')
        def run(args):
            result=subprocess.run([str(x) for x in args],cwd=root,capture_output=True,timeout=30,creationflags=flags)
            if result.returncode:
                raise service.DomainError('优惠文案排版预检失败，请稍后重试',409)
            return result.stdout
        for i,text in enumerate(texts):
            selected=['','',''];selected[i]=text
            value={'texts':selected,'resolved':layout,'images':[]}
            layer=make_layer(root,value,font,ffmpeg,run)
            raw=run([str(ffmpeg),'-v','error','-i',str(layer),'-f','rawvideo','-pix_fmt','rgba','-'])
            if len(raw)!=720*1280*4:
                raise service.DomainError('优惠排版检查画幅异常',409)
            x0,y0,x1,y1=boxes[i]
            for pixel,alpha in enumerate(raw[3::4]):
                if alpha>8 and not (x0<=pixel%720<=x1 and y0<=pixel//720<=y1):
                    raise service.DomainError(f'第{i+1}句优惠文字过长，会遮挡其他内容；请缩短文案或调整断行',422)
    if len(_TEXT_CHECKS)>=128:
        _TEXT_CHECKS.clear()
    _TEXT_CHECKS[key]=True


def preview(identifier, product_id, signature):
    with _PREVIEW_LOCK:
        return _preview(identifier, product_id, signature)


def _preview(identifier, product_id, signature):
    from . import finishing, finishing_packaging, production
    master, _, _, _ = finishing._master(identifier, product_id)
    value = finishing.render_config(identifier, product_id, master)
    if not value or value['signature'] != signature:
        raise service.DomainError('包装设置已变化，请保存后刷新预览', 409)
    if not value.get('packaging', {}).get('enabled'):
        raise service.DomainError('商品包装尚未启用', 409)
    root = production.folder(identifier)/'packaging-previews'/signature[:32]
    root.mkdir(parents=True, exist_ok=True)
    output = root/'packaging-overlay.png'
    font = voiced_render.thai_font()
    expected={'signature':signature,'renderer':RENDER_VERSION,'font_sha256':font['sha256']}
    try:
        state=json.loads((root/'preview.json').read_text(encoding='utf-8'))
        if all(state.get(key)==val for key,val in expected.items()) and output.is_file() and service.file_hash(output)==state.get('sha256'):
            return output
    except (OSError,ValueError):
        pass
    # A still-image preview has no narration. Freeze only its image assets;
    # full finishing.freeze also prepares optional audio for real exports.
    package, _ = finishing_packaging.freeze(root, value)
    shutil.copyfile(font['path'], root/'ThaiFont.ttf')
    def execute(args):
        return finishing._execute(args, cwd=root)
    result=make_layer(root, package, font, finishing._ffmpeg(), execute)
    service.atomic_json(root/'preview.json',expected|{'sha256':service.file_hash(result)})
    return result
