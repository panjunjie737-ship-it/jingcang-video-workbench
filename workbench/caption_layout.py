"""Thai word wrapping, retaining cue timing, checked by the export renderer.

Windows' bundled ICU supplies dictionary word boundaries. GDI only estimates a
line width; FFmpeg/libass validates the actual shaped glyph pixels before use.
This is presentation wrapping, not speech alignment or semantic rewriting.
"""
import copy
import ctypes
import json
import math
import re
import shutil
import subprocess
import tempfile
import threading
import unicodedata
from pathlib import Path

from . import service, voiced_render

VERSION = 'thai-icu-pixel-wrap-v1'
_CACHE = {}
_LOCK = threading.RLock()


def graphemes(text):
    """Conservative Thai clusters, used only for tokens wider than a full line."""
    result = []
    for char in text:
        attach = (unicodedata.category(char).startswith('M') or char in '\ufe0e\ufe0f\u200d\u0e30\u0e32\u0e33' or
                  (result and (result[-1].endswith('\u200d') or result[-1][-1] in '\u0e40\u0e41\u0e42\u0e43\u0e44')))
        if result and attach:
            result[-1] += char
        else:
            result.append(char)
    return result


def _dictionary_words(text):
    """Return real ICU boundaries, allowing callers to choose a safe fallback."""
    if not text:
        return []
    lib = ctypes.WinDLL('icu.dll')
    lib.ubrk_open.restype = ctypes.c_void_p
    lib.ubrk_open.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint16), ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
    lib.ubrk_first.argtypes = [ctypes.c_void_p]; lib.ubrk_first.restype = ctypes.c_int
    lib.ubrk_next.argtypes = [ctypes.c_void_p]; lib.ubrk_next.restype = ctypes.c_int
    lib.ubrk_close.argtypes = [ctypes.c_void_p]
    raw = text.encode('utf-16-le')
    array = (ctypes.c_uint16 * (len(raw)//2)).from_buffer_copy(raw)
    status = ctypes.c_int(0)
    iterator = lib.ubrk_open(1, b'th', array, len(array), ctypes.byref(status))
    if not iterator or status.value > 0:
        raise RuntimeError('ICU unavailable')
    try:
        start = lib.ubrk_first(iterator); tokens = []
        while True:
            end = lib.ubrk_next(iterator)
            if end < 0:
                break
            tokens.append(raw[start*2:end*2].decode('utf-16-le')); start = end
        return tokens
    finally:
        lib.ubrk_close(iterator)


def words(text):
    """Use installed ICU Thai dictionary segmentation; no generated wording."""
    try:
        return _dictionary_words(text)
    except (AttributeError, OSError, RuntimeError):
        # Safe geometric fallback only. Never label it semantic segmentation.
        return graphemes(text)


def _whole_word_wrap(text, width, measure):
    """Batch editing may move newlines, but must never break an oversized word."""
    flat = text.replace('\r', '').replace('\n', '')
    try:
        tokens = _dictionary_words(flat)
    except (AttributeError, OSError, RuntimeError):
        # Whitespace is a known boundary; Thai without a dictionary remains one
        # token instead of silently falling back to one character per "word".
        tokens = re.findall(r'\S+\s*|\s+', flat)
    lines, line = [], ''
    for token in tokens:
        if measure(token) > width:
            return None
        if line and measure(line + token) > width:
            lines.append(line)
            line = ''
        line += token
    lines.append(line)
    return '\n'.join(lines) if len(lines) <= 2 else None


def reflow_batch(captions, style, font=None, packaging=False):
    """Read-only, best-effort draft reflow: failures retain their original cue."""
    font = font or voiced_render.thai_font()
    ffmpeg = service.settings()['engine'] / 'tools/ffmpeg/bin/ffmpeg.exe'
    measure = _Width(font, style['font_size'])
    output, results = copy.deepcopy(captions), []
    summary = {'total': len(captions), 'changed': 0, 'unchanged': 0, 'needs_split': 0, 'errors': 0}
    try:
        for index, (cue, target) in enumerate(zip(captions, output)):
            status, message = 'needs_split', '两行放不下完整词语；请减小字号，或按真实口播气口拆成多屏。已保留原字幕和时间。'
            try:
                budget = 720 - style['margin_l'] - style['margin_r'] - 2 * (style['outline'] + 3)
                for attempt in range(8):
                    text = _whole_word_wrap(cue['text'], budget, measure)
                    if text is None:
                        break
                    bounds = render_rgba(text, style, font, ffmpeg)
                    horizontal = bounds['left'] >= style['margin_l'] and bounds['right'] <= 720 - style['margin_r']
                    vertical = bounds['top'] >= (330 if packaging else 150) and bounds['bottom'] <= 1280 - style['margin_v'] + 4
                    if horizontal and vertical:
                        target['text'] = text
                        status = 'changed' if text != cue['text'] else 'unchanged'
                        message = '已按完整词语换行，未修改文案或时间。' if status == 'changed' else '当前字幕已适合两行内显示。'
                        break
                    if not vertical:
                        message = '当前字幕位置空间不足；请调整位置或按真实口播气口拆屏。已保留原字幕和时间。'
                        break
                    budget *= .90
            except service.DomainError as error:
                status, message = 'error', str(error) + '；此条保留原字幕，其余字幕继续处理。'
            summary['errors' if status == 'error' else status] += 1
            results.append({'index': index, 'id': cue.get('id'), 'slot_id': cue['slot_id'], 'status': status, 'message': message})
    finally:
        measure.close()
    return {'captions': output, 'results': results, 'summary': summary}


class _Width:
    def __init__(self, font, size):
        self.size = size
        self.gdi = None
        try:
            gdi = ctypes.WinDLL('gdi32')
            class LogFont(ctypes.Structure):
                _fields_ = [(key, ctypes.c_long) for key in ('height', 'width', 'escapement', 'orientation', 'weight')] + [
                    (key, ctypes.c_ubyte) for key in ('italic', 'underline', 'strike', 'charset', 'outprecision', 'clipprecision', 'quality', 'pitch')] + [('face', ctypes.c_wchar * 32)]
            gdi.CreateCompatibleDC.argtypes = [ctypes.c_void_p]; gdi.CreateCompatibleDC.restype = ctypes.c_void_p
            gdi.CreateFontIndirectW.argtypes = [ctypes.POINTER(LogFont)]; gdi.CreateFontIndirectW.restype = ctypes.c_void_p
            gdi.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]; gdi.SelectObject.restype = ctypes.c_void_p
            gdi.DeleteObject.argtypes = [ctypes.c_void_p]; gdi.DeleteDC.argtypes = [ctypes.c_void_p]
            gdi.GetTextExtentPoint32W.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p]
            spec = LogFont(); spec.height = -math.ceil(size); spec.weight = 400; spec.face = font['name'][:31]
            self.dc = gdi.CreateCompatibleDC(None)
            self.object = gdi.CreateFontIndirectW(ctypes.byref(spec))
            if not self.dc or not self.object:
                raise OSError('font metrics')
            self.previous = gdi.SelectObject(self.dc, self.object)
            self.gdi = gdi
        except (AttributeError, OSError):
            pass

    def __call__(self, text):
        if self.gdi:
            result = (ctypes.c_long * 2)()
            if self.gdi.GetTextExtentPoint32W(self.dc, text, len(text.encode('utf-16-le'))//2, ctypes.byref(result)):
                return result[0]
        return sum(self.size if ord(c) > 255 else self.size*.65 for c in text if not unicodedata.category(c).startswith('M'))

    def close(self):
        if self.gdi:
            self.gdi.SelectObject(self.dc, self.previous)
            self.gdi.DeleteObject(self.object); self.gdi.DeleteDC(self.dc)


def safe_text(value):
    return value.replace('\\', '／').replace('{', '（').replace('}', '）').replace('\r', '').replace('\n', r'\N')


def ass_header(style, font):
    return ('[Script Info]\nScriptType: v4.00+\nPlayResX: 720\nPlayResY: 1280\nWrapStyle: 2\nScaledBorderAndShadow: yes\n'
        '[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n'
        f'Style: Default,{font["name"]},{style["font_size"]},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,{style["outline"]},1,2,{style["margin_l"]},{style["margin_r"]},{style["margin_v"]},1\n'
        '[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n')


def wrap(text, width, measure):
    output = []
    for paragraph in text.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        line = ''
        for token in words(paragraph):
            pieces = [token] if measure(token) <= width else graphemes(token)
            for piece in pieces:
                if line and measure(line + piece) > width:
                    output.append(line); line = ''
                line += piece
        output.append(line)
    return '\n'.join(output)


def render_rgba(text, style, font, ffmpeg, target=None):
    """The same ASS style used by MP4, for real shaped-glyph geometry checks."""
    with tempfile.TemporaryDirectory(prefix='caption-layout-') as temp:
        root = Path(temp)
        shutil.copyfile(font['path'], root / 'ThaiFont.ttf')
        (root / 'check.ass').write_text(ass_header(style, font) +
            'Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,' + safe_text(text) + '\n', encoding='utf-8')
        args = [str(ffmpeg), '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'color=c=black@0:s=720x1280:d=1:r=1,format=rgba',
                '-vf', 'ass=filename=check.ass:fontsdir=.:alpha=1,format=rgba', '-frames:v', '1', '-threads', '1',
                '-f', 'rawvideo', '-pix_fmt', 'rgba', '-']
        try:
            raw = subprocess.run(args, cwd=root, check=True, capture_output=True, timeout=30,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
        except (OSError, subprocess.SubprocessError) as error:
            raise service.DomainError('泰文字幕排版预检未完成，请稍后重试', 409) from error
        if len(raw) != 720*1280*4:
            raise service.DomainError('字幕排版检查画幅异常', 409)
        if target:
            subprocess.run([str(ffmpeg), '-v', 'error', '-nostdin', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', '720x1280',
                '-i', '-', '-frames:v', '1', '-threads', '1', str(target)], input=raw, check=True, capture_output=True,
                timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        pixels = [i for i, alpha in enumerate(raw[3::4]) if alpha > 8]
        if not pixels:
            raise service.DomainError('字幕没有可显示的字符', 422)
        return {'left': min(i % 720 for i in pixels), 'right': max(i % 720 for i in pixels),
                'top': min(pixels)//720, 'bottom': max(pixels)//720}


def prepare(captions, style, font=None, packaging=False):
    font = font or voiced_render.thai_font()
    ffmpeg = service.settings()['engine'] / 'tools/ffmpeg/bin/ffmpeg.exe'
    key = service.json_text([VERSION, font['sha256'], style, [c['text'] for c in captions], bool(packaging)])
    with _LOCK:
        if key in _CACHE:
            stored = _CACHE[key]
        else:
            measure = _Width(font, style['font_size'])
            stored = []
            try:
                available = 720-style['margin_l']-style['margin_r']
                for cue in captions:
                    budget = available - 2*(style['outline']+3)
                    for attempt in range(8):
                        text = wrap(cue['text'], budget, measure)
                        bounds = render_rgba(text, style, font, ffmpeg)
                        horizontal = bounds['left'] >= style['margin_l'] and bounds['right'] <= 720-style['margin_r']
                        vertical = bounds['top'] >= (330 if packaging else 150) and bounds['bottom'] <= 1280-style['margin_v']+4
                        if horizontal and vertical:
                            break
                        if not vertical:
                            raise service.DomainError(cue.get('slot_id', '') + ' 字幕过长，排版会遮挡其他区域；请按实际口播气口拆成多条字幕再保存，不能自动平均时长', 422)
                        budget *= .90
                    else:
                        raise service.DomainError('字幕无法安全排版，请减少字号或按真实气口拆分', 422)
                    stored.append({'text': text, 'bounds': bounds, 'lines': len(text.split('\n'))})
            finally:
                measure.close()
            if len(_CACHE) >= 128:
                _CACHE.clear()
            _CACHE[key] = stored
    result = [copy.deepcopy(cue) | copy.deepcopy(layout) for cue, layout in zip(captions, stored)]
    warnings = [row.get('slot_id', '') + f' 当前字幕需 {row["lines"]} 行才能完整显示；建议按真实气口细分。此处仅断行，未改变口播或时间。'
                for row in result if row['lines'] > 2]
    return {'captions': result, 'warnings': warnings, 'version': VERSION,
            'font_sha256': font['sha256'], 'segmentation': 'ICU Thai word boundaries with grapheme fallback; timing unchanged'}
