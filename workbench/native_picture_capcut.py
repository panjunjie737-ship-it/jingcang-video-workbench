"""Isolated CapCut 9.4 native drafts, based on local plaintext format observations.

No CapCut/global draft registry is opened or changed. The output must not exist.
Times are integer microseconds. Fonts are optional explicitly supplied local files.
Schema 1 retains the whole-original contract. Schema 2 uses a sources registry
and source_id per video row, permitting partial/repeated sources while keeping
the target continuous and video speeds between 0.8 and 1, allowing at most one
32 kHz sample of endpoint quantization for intervals of at least one frame.
Usage: python native_capcut.py build --plan plan.json --output NEW_FOLDER --ffprobe ...
       python native_capcut.py validate --package NEW_FOLDER --ffprobe ...
The exported plan.json can be used to rebuild into a different NEW_FOLDER.
Static validation is not a claim that CapCut has opened/rendered the draft.
"""
from __future__ import annotations

import argparse
import copy
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import time
import uuid
import wave

ADAPTER_VERSION = "capcut-9.4-local-multisource-v2"
LEGACY_ADAPTER_VERSION = "capcut-9.4-local-v1"
MATERIAL_KEYS = ("flowers videos tail_leaders audios images texts effects stickers canvases "
                 "transitions audio_effects audio_fades beats material_animations placeholders "
                 "placeholder_infos speeds common_mask chromas text_templates realtime_denoises "
                 "audio_pannings audio_pitch_shifts video_trackings hsl drafts color_curves hsl_curves "
                 "primary_color_wheels log_color_wheels video_effects ai_text_effects audio_balances "
                 "handwrites manual_deformations manual_beautys plugin_effects sound_channel_mappings "
                 "green_screens shapes material_colors digital_humans digital_human_model_dressing "
                 "smart_crops ai_translates audio_track_indexes loudnesses vocal_beautifys "
                 "vocal_separations smart_relights time_marks multi_language_refs video_shadows "
                 "video_strokes video_radius").split()


class PlanError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise PlanError(message)


def new_id():
    return str(uuid.uuid4()).upper()


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def us(value, label):
    require(type(value) is int and value >= 0, f"{label} must be a nonnegative integer in microseconds")
    return value


def span(row, start_key, end_key):
    start, end = us(row[start_key], start_key), us(row[end_key], end_key)
    require(end > start, f"Invalid {start_key}/{end_key} range")
    return start, end


def caption_y(row, plan):
    value = row.get("transform_y", plan.get("caption_transform_y", -0.65))
    require(type(value) in (int, float) and math.isfinite(value) and -0.95 <= value <= 0.95,
            "Caption transform_y must be finite and within -0.95 to 0.95")
    return float(value)


def resolve_path(value, base):
    path = Path(value)
    return (path if path.is_absolute() else Path(base) / path).resolve()


def verified_input(item, base):
    path = resolve_path(item["path"], base)
    require(path.is_file(), "Input media file does not exist")
    expected = item.get("sha256", "")
    require(isinstance(expected, str) and len(expected) == 64 and
            all(c in "0123456789abcdefABCDEF" for c in expected), "Media sha256 is required")
    require(sha256(path) == expected.lower(), "Input media SHA256 mismatch")
    return path


def probe_video(path, ffprobe):
    result = subprocess.run([str(ffprobe), "-v", "error", "-show_streams", "-show_format",
                             "-of", "json", str(path)], capture_output=True, timeout=60, check=False)
    require(result.returncode == 0, "ffprobe could not read source video")
    data = json.loads(result.stdout)
    video = next((x for x in data.get("streams", []) if x.get("codec_type") == "video"), None)
    require(video is not None, "Source has no video stream")
    duration = video.get("duration", data.get("format", {}).get("duration"))
    require(duration is not None and math.isfinite(float(duration)) and float(duration) > 0,
            "Source video duration unavailable")
    return {"duration_us": round(float(duration) * 1_000_000), "width": int(video["width"]),
            "height": int(video["height"]), "has_audio": any(x.get("codec_type") == "audio" for x in data["streams"])}


def probe_wav(path):
    try:
        with wave.open(str(path), "rb") as sound:
            require(sound.getcomptype() == "NONE" and sound.getnframes() > 0, "Only nonempty PCM WAV is supported")
            return {"duration_us": round(sound.getnframes() * 1_000_000 / sound.getframerate()),
                    "samples": sound.getnframes(), "sample_rate": sound.getframerate(),
                    "channels": sound.getnchannels()}
    except (wave.Error, EOFError) as exc:
        raise PlanError("Audio row must be a readable PCM WAV") from exc


def inspect_plan(plan, base, ffprobe):
    schema = plan.get("schema_version", 1)
    require(schema in (1, 2), "Unsupported plan schema")
    require(isinstance(plan.get("name"), str) and plan["name"].strip(), "Draft name is required")
    fps = plan.get("fps", 30)
    require(type(fps) in (int, float) and math.isfinite(fps) and 1 <= fps <= 120, "Invalid fps")
    for dimension in ("width", "height"):
        require(type(plan["canvas"][dimension]) is int and 16 <= plan["canvas"][dimension] <= 8192,
                "Invalid canvas size")
    require(plan.get("original_audio_muted", True) is True, "Original reference audio must start muted")
    caption_y({}, plan)
    source_path = verified_input(plan["source"], base)
    source = probe_video(source_path, ffprobe)
    sources = {"original": {"path": source_path, "info": source}}
    if schema == 2:
        declarations = plan.get("sources")
        require(isinstance(declarations, dict) and "original" in declarations,
                "Multi-source plan requires sources.original")
        for identifier, item in declarations.items():
            require(isinstance(identifier, str) and bool(identifier.strip()) and isinstance(item, dict),
                    "Invalid source declaration")
            path = verified_input(item, base)
            if identifier == "original":
                require(path == source_path, "sources.original differs from the original source")
            else:
                sources[identifier] = {"path": path, "info": probe_video(path, ffprobe)}
        require(not plan.get("excluded_source_ranges"),
                "Schema 2 uses explicit source rows, not whole-original exclusion ranges")
    video_rows = plan.get("video_segments", [])
    require(video_rows, "Video segments are required")
    exclusions = []
    for row in plan.get("excluded_source_ranges", []):
        start, end = span(row, "start_us", "end_us")
        require(isinstance(row.get("approval"), str) and row["approval"].strip(),
                "Excluded source ranges require explicit approval text")
        exclusions.append((start, end))
    require(exclusions == sorted(exclusions), "Excluded ranges must be sorted")
    source_ranges, target_end = [], 0
    labels = []
    for row in video_rows:
        source_id = row.get("source_id") if schema == 2 else "original"
        require(isinstance(source_id, str) and source_id in sources, "Video source_id is not declared")
        ss, se = span(row, "source_start_us", "source_end_us")
        ts, te = span(row, "target_start_us", "target_end_us")
        require(ts == target_end, "Video must cover target continuously from zero without overlap")
        if schema == 1:
            require(not source_ranges or ss >= source_ranges[-1][1], "Original video must not repeat or reorder")
        require(se <= sources[source_id]["info"]["duration_us"], "Video source range exceeds source duration")
        if schema == 2:
            source_duration, target_duration = se - ss, te - ts
            strict_speed = 4 * target_duration <= 5 * source_duration and source_duration <= target_duration
            # A 32 kHz sample is exactly 125/4 microseconds. Compare duration
            # errors with integers so the 0.8 boundary cannot gain float slack.
            # Subframe spans retain strict limits: absolute slack there could
            # otherwise turn a tiny interval into a genuine 2x or 0.5x retime.
            full_frame = min(source_duration, target_duration) * Fraction(str(fps)) >= 1_000_000
            quantized_speed = (full_frame and 4 * (source_duration - target_duration) <= 125
                               and 4 * (4 * target_duration - 5 * source_duration) <= 625)
            require(strict_speed or quantized_speed,
                    "Multi-source video speed must be within 0.8–1")
        if se - ss != te - ts:
            require(row.get("approved_video_retime") is True and
                    isinstance(row.get("retime_approval"), str) and row["retime_approval"].strip(),
                    "Unequal video spans require explicit approved_video_retime and retime_approval")
            require(0.1 <= (se - ss) / (te - ts) <= 10, "Approved video speed outside supported 0.1–10")
        source_ranges.append((ss, se)); target_end = te
        labels.append(row["id"])
    require(len(labels) == len(set(labels)), "Video row IDs must be unique")
    if schema == 1:
        covered_end = 0
        for start, end in sorted(source_ranges + exclusions):
            require(start == covered_end, "Source video coverage has an unapproved gap or overlap")
            covered_end = end
        require(covered_end == source["duration_us"], "Whole source must be covered except approved exclusions")
    audio = []
    audio_end = 0
    audio_labels = []
    for row in plan.get("audio_rows", []):
        start, end = span(row, "target_start_us", "target_end_us")
        require(start >= audio_end, "Voiceover rows must be ordered and must not overlap")
        require(end <= target_end, "Voiceover exceeds video timeline")
        path = verified_input(row, base)
        info = probe_wav(path)
        require(end - start == info["duration_us"], "Full WAV must be retained without trimming or retiming")
        audio.append({"path": path, **info})
        audio_labels.append(row["id"]); audio_end = end
    require(len(audio_labels) == len(set(audio_labels)), "Audio row IDs must be unique")
    for language, rows in plan.get("captions", {}).items():
        require(language in ("zh", "th"), "Only zh/th caption tracks are supported")
        prior = 0
        caption_labels = []
        for row in rows:
            caption_y(row, plan)
            start, end = span(row, "start_us", "end_us")
            require(start >= prior and end <= target_end, "Caption overlaps or exceeds timeline")
            require(isinstance(row["text"], str) and row["text"].strip(), "Caption text must not be blank")
            prior = end; caption_labels.append(row["id"])
        require(len(caption_labels) == len(set(caption_labels)), "Caption IDs must be unique per language")
    fonts = {}
    for lang, item in plan.get("fonts", {}).items():
        require(lang in ("zh", "th"), "Unsupported font language")
        require(isinstance(item, dict), "Font requires path and sha256")
        fonts[lang] = verified_input(item, base)
    return {"source_path": source_path, "source": source, "sources": sources, "audio": audio,
            "fonts": fonts, "duration_us": target_end}


def timerange(start, end):
    return {"start": start, "duration": end - start}


def platform():
    return {"os": "windows", "os_version": "", "app_id": 359289, "app_version": "9.4.0",
            "app_source": "cc", "device_id": "", "hard_disk_id": "", "mac_address": ""}


def content_template(timeline_id, plan, duration):
    return {"id": timeline_id, "version": 360000, "new_version": "185.0.0", "name": "",
            "duration": duration, "create_time": 0, "update_time": 0, "fps": float(plan.get("fps", 30)),
            "is_drop_frame_timecode": False, "color_space": -1,
            "config": {"video_mute": False, "record_audio_last_index": 1, "extract_audio_last_index": 1,
                       "original_sound_last_index": 1, "subtitle_recognition_id": "", "subtitle_taskinfo": [],
                       "lyrics_recognition_id": "", "lyrics_taskinfo": [], "subtitle_sync": True,
                       "lyrics_sync": True, "voice_change_sync": False, "sticker_max_index": 1,
                       "adjust_max_index": 1, "material_save_mode": 0, "export_range": None,
                       "maintrack_adsorb": True, "combination_max_index": 1, "attachment_info": [],
                       "zoom_info_params": None, "system_font_list": [], "multi_language_mode": "none",
                       "multi_language_main": "none", "multi_language_current": "none", "multi_language_list": [],
                       "subtitle_keywords_config": None, "use_float_render": False, "hdr_vivid": False},
            "canvas_config": {"ratio": "original", **plan["canvas"], "background": None}, "tracks": [],
            "group_container": None, "materials": {key: [] for key in MATERIAL_KEYS},
            "keyframes": {key: [] for key in "videos audios texts stickers filters adjusts handwrites effects".split()},
            "keyframe_graph_list": [], "platform": platform(), "last_modified_platform": platform(),
            "mutable_config": None, "cover": None, "retouch_cover": None, "extra_info": None,
            "relationships": [], "mixed_track_mode_on": False, "render_index_track_mode_on": True,
            "free_render_index_mode_on": False, "static_cover_image_path": "", "source": "default",
            "time_marks": None, "path": "", "lyrics_effects": [], "uneven_animation_template_info":
            {"composition": "", "content": "", "order": "", "sub_template_info_list": []},
            "draft_type": "video", "smart_ads_info": {"page_from": "", "routine": "", "draft_url": ""},
            "function_assistant_info": {}}


def track(kind, name):
    return {"id": new_id(), "type": kind, "segments": [], "flag": 0, "attribute": 0,
            "name": name, "is_default_name": False}


def segment(kind, material_id, target, source=None, *, visible=True, render_index=0, y=0.0):
    return {"id": new_id(), "source_timerange": source, "target_timerange": target,
            "render_timerange": {"start": 0, "duration": 0}, "desc": "", "state": 0, "speed": 1.0,
            "is_loop": False, "is_tone_modify": False, "reverse": False, "intensifies_audio": False,
            "cartoon": False, "volume": 0.0 if kind == "video" else 1.0, "last_nonzero_volume": 1.0,
            "clip": None if kind == "audio" else {"scale": {"x": 1.0, "y": 1.0}, "rotation": 0.0,
                        "transform": {"x": 0.0, "y": y}, "flip": {"vertical": False, "horizontal": False}, "alpha": 1.0},
            "uniform_scale": None if kind == "audio" else {"on": True, "value": 1.0},
            "material_id": material_id, "extra_material_refs": [], "render_index": render_index,
            "keyframe_refs": [], "enable_lut": kind == "video", "enable_adjust": kind == "video",
            "enable_hsl": False, "visible": visible, "group_id": "", "enable_color_curves": True,
            "enable_hsl_curves": True, "track_render_index": render_index, "hdr_settings": None,
            "hdr_vivid_settings": None, "enable_color_wheels": True, "track_attribute": 0,
            "is_placeholder": False, "template_id": "", "enable_smart_color_adjust": False,
            "template_scene": "default", "common_keyframes": [], "caption_info": None,
            "responsive_layout": {"enable": False, "target_follow": "", "size_layout": 0,
                                  "horizontal_pos_layout": 0, "vertical_pos_layout": 0},
            "enable_color_match_adjust": False, "enable_color_correct_adjust": False,
            "enable_adjust_mask": False, "raw_segment_id": "", "lyric_keyframes": None,
            "enable_video_mask": True, "digital_human_template_group_id": "", "color_correct_alg_result": "",
            "source": "segmentsourcenormal", "enable_mask_stroke": False, "enable_mask_shadow": False,
            "enable_color_adjust_pro": False, "segment_color_tag": ""}


def supporting(content, seg, kind):
    speed = {"id": new_id(), "type": "speed", "mode": 0, "speed": seg["speed"], "curve_speed": None}
    content["materials"]["speeds"].append(speed); seg["extra_material_refs"].append(speed["id"])
    sound = {"id": new_id(), "type": "none", "audio_channel_mapping": 0, "is_config_open": False}
    content["materials"]["sound_channel_mappings"].append(sound); seg["extra_material_refs"].append(sound["id"])
    if kind == "video":
        canvas = {"id": new_id(), "type": "canvas_color", "color": "", "blur": 0.0, "image": "",
                  "album_image": "", "image_id": "", "image_name": "", "source_platform": 0, "team_id": ""}
        content["materials"]["canvases"].append(canvas); seg["extra_material_refs"].append(canvas["id"])


def video_material(path, info):
    result = {"id": new_id(), "unique_id": new_id(), "type": "video", "duration": info["duration_us"],
              "path": path, "width": info["width"], "height": info["height"], "has_audio": info["has_audio"],
              "category_name": "local", "material_name": Path(path).name, "crop_ratio": "free", "crop_scale": 1.0,
              "crop": {"upper_left_x": 0.0, "upper_left_y": 0.0, "upper_right_x": 1.0, "upper_right_y": 0.0,
                       "lower_left_x": 0.0, "lower_left_y": 1.0, "lower_right_x": 1.0, "lower_right_y": 1.0},
              "audio_fade": None, "extra_type_option": 0, "source": 0, "source_platform": 0, "check_flag": 62978047,
              "has_sound_separated": False, "is_text_edit_overdub": False, "is_ai_generate_content": False,
              "aigc_type": "none", "picture_from": "none", "is_unified_beauty_mode": False,
              "is_set_beauty_mode": False, "stable": {"stable_level": 0, "matrix_path": "", "time_range": timerange(0, 0)},
              "matting": {"flag": 0, "path": "", "interactiveTime": [], "strokes": [],
                          "has_use_quick_brush": False, "has_use_quick_eraser": False},
              "video_algorithm": {"algorithms": [], "time_range": timerange(0, 0), "path": "", "gameplay_configs": []}}
    for key in "local_id reverse_path intensifies_path reverse_intensifies_path intensifies_audio_path cartoon_path category_id material_id material_url formula_id team_id local_material_id origin_material_id request_id media_path".split():
        result[key] = ""
    return result


def audio_material(path, info, name):
    return {"id": new_id(), "unique_id": new_id(), "type": "extract_music", "name": name,
            "duration": info["duration_us"], "path": path, "category_name": "local", "wave_points": [],
            "source_platform": 0, "check_flag": 1, "music_id": "", "app_id": "", "text_id": "",
            "tone_type": "", "video_id": "", "effect_id": "", "resource_id": "", "third_resource_id": "",
            "category_id": "", "intensifies_path": "", "formula_id": "", "team_id": "", "local_material_id": "",
            "is_text_edit_overdub": False, "is_ugc": False, "is_ai_clone_tone": False,
            "copyright_limit_type": "none", "source_from": ""}


def text_material(text, language, font_path):
    solid = lambda color: {"render_type": "solid", "solid": {"alpha": 1.0, "color": color}}
    rich = {"text": text, "styles": [{"fill": {"alpha": 1.0, "content": solid([1.0, 1.0, 1.0])},
             "font": {"id": "", "path": font_path}, "range": [0, len(text.encode("utf-16-le")) // 2], "size": 8.0,
             "strokes": [{"alpha": 1.0, "content": solid([0.0, 0.0, 0.0]), "width": 0.06}], "useLetterColor": True}]}
    return {"id": new_id(), "type": "subtitle", "name": "", "recognize_text": text,
            "recognize_task_id": "", "recognize_model": "", "punc_model": "", "base_content": "",
            "content": json.dumps(rich, ensure_ascii=False, separators=(",", ":")),
            "words": {"start_time": [], "end_time": [], "text": []},
            "current_words": {"start_time": [], "end_time": [], "text": []}, "global_alpha": 1.0,
            "combo_info": {"text_templates": []}, "layer_weight": 1, "letter_spacing": 0.0, "line_spacing": 0.02,
            "has_shadow": False, "border_alpha": 1.0, "border_color": "#000000", "border_width": 0.06,
            "border_mode": 0, "text_color": "#ffffff", "text_alpha": 1.0, "font_name": "", "font_title": "none",
            "font_size": 10.0, "font_path": font_path, "font_id": "", "font_resource_id": "", "font_url": "",
            "initial_scale": 1.0, "typesetting": 0, "alignment": 1, "line_feed": 1,
            "use_effect_default_color": True, "is_rich_text": False, "shape_clip_x": False, "shape_clip_y": False,
            "text_to_audio_ids": [], "bold_width": 0.0, "italic_degree": 0, "underline": False,
            "sub_type": 5, "check_flag": 15, "text_size": 30, "fonts": [], "background_color": "#000000",
            "background_alpha": 0.0, "background_style": 0, "language": "zh-CN" if language == "zh" else "th-TH",
            "fixed_width": -1.0, "fixed_height": -1.0, "autoAdaptCanvasEnabled": False, "line_max_width": 0.82,
            "oneline_cutoff": False, "cutoff_postfix": "", "subtitle_keywords": None, "inner_padding": -1.0,
            "multi_language_current": "none", "source_from": "", "group_id": "", "translate_original_text": ""}


def build(plan, output_dir, ffprobe, *, base_dir=None, delivery_path=None):
    """Create a new self-contained folder; never overwrite or register an existing draft."""
    base_dir = Path(base_dir or Path.cwd()).resolve()
    output = Path(output_dir).resolve()
    require(not output.exists(), "Output already exists; existing drafts are never overwritten")
    delivery = Path(delivery_path).resolve() if delivery_path else output
    info = inspect_plan(plan, base_dir, ffprobe)
    output.parent.mkdir(parents=True, exist_ok=True)
    # Normal mkdir inherits the delivery parent's ACL on Windows. mkdtemp's
    # private ACL survives rename and can prevent ordinary CapCut from reading it.
    staging = output.parent / (".native-stage-" + uuid.uuid4().hex)
    staging.mkdir()  # exist_ok=False: never adopt or remove a pre-existing folder.
    try:
        normalized = copy.deepcopy(plan); normalized["schema_version"] = plan.get("schema_version", 1)
        normalized["original_audio_muted"] = True
        files = []

        def copy_media(path, name, expected):
            rel = "media/" + name
            target = staging / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            require(sha256(target) == expected.lower() and sha256(path) == expected.lower(),
                    "Media changed during copy")
            files.append({"relative_path": rel, "sha256": expected.lower(), "size": target.stat().st_size})
            return rel, (delivery / rel).as_posix()

        video_paths = {}
        for index, (identifier, item) in enumerate(info["sources"].items()):
            suffix = item["path"].suffix.lower()
            if suffix not in (".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"):
                suffix = ".mp4"  # bytes are copied, not transcoded.
            declaration = plan["sources"][identifier] if normalized["schema_version"] == 2 else plan["source"]
            name = "source" if identifier == "original" else f"source-{index:03d}"
            rel, absolute = copy_media(item["path"], name + suffix, declaration["sha256"])
            video_paths[identifier] = absolute
            if identifier == "original":
                normalized["source"]["path"] = rel
            if normalized["schema_version"] == 2:
                normalized["sources"][identifier]["path"] = rel
        audio_paths = []
        for index, (row, audio_info) in enumerate(zip(plan.get("audio_rows", []), info["audio"]), 1):
            rel, absolute = copy_media(audio_info["path"], f"voice-{index:03d}.wav", row["sha256"])
            normalized["audio_rows"][index - 1]["path"] = rel; audio_paths.append(absolute)
        font_paths = {}
        for lang, path in info["fonts"].items():
            rel, absolute = copy_media(path, f"font-{lang}{path.suffix.lower()}", plan["fonts"][lang]["sha256"])
            normalized["fonts"][lang]["path"] = rel; font_paths[lang] = absolute

        timeline_id, project_id, draft_id = new_id(), new_id(), new_id()
        content = content_template(timeline_id, plan, info["duration_us"])
        video_mats = {identifier: video_material(video_paths[identifier], item["info"])
                      for identifier, item in info["sources"].items()}
        content["materials"]["videos"].extend(video_mats.values())
        video_track = track("video", "原视频 · 原声静音参考" if normalized["schema_version"] == 1 else "已选择画面 · 原声静音")
        for row in plan["video_segments"]:
            target = timerange(row["target_start_us"], row["target_end_us"])
            source = timerange(row["source_start_us"], row["source_end_us"])
            material = video_mats[row["source_id"] if normalized["schema_version"] == 2 else "original"]
            seg = segment("video", material["id"], target, source)
            seg["speed"] = source["duration"] / target["duration"]
            supporting(content, seg, "video"); video_track["segments"].append(seg)
        audio_track = track("audio", "泰语口播 · 独立分段")
        for row, audio_info, path in zip(plan.get("audio_rows", []), info["audio"], audio_paths):
            mat = audio_material(path, audio_info, f"{row['id']} · {row.get('speaker', '')}")
            content["materials"]["audios"].append(mat)
            seg = segment("audio", mat["id"], timerange(row["target_start_us"], row["target_end_us"]),
                          timerange(0, audio_info["duration_us"]))
            supporting(content, seg, "audio"); audio_track["segments"].append(seg)
        caption_tracks = []
        for language in ("zh", "th"):
            rows = plan.get("captions", {}).get(language, [])
            if not rows:
                continue
            caption_track = track("text", "中文对照 · 默认隐藏" if language == "zh" else "泰文字幕 · 可编辑")
            for row in rows:
                mat = text_material(row["text"], language, font_paths.get(language, ""))
                content["materials"]["texts"].append(mat)
                seg = segment("text", mat["id"], timerange(row["start_us"], row["end_us"]),
                              visible=language == "th", render_index=1001 if language == "zh" else 1000,
                              y=caption_y(row, plan))
                caption_track["segments"].append(seg)
            caption_tracks.append(caption_track)
        content["tracks"] = caption_tracks + [video_track, audio_track]
        now = time.time_ns() // 1000
        project = {"config": {"color_space": -1, "hdr_vivid": False, "mixed_track_mode_on": False,
                               "render_index_track_mode_on": False, "use_float_render": False},
                   "id": project_id, "main_timeline_id": timeline_id, "create_time": now, "update_time": now,
                   "version": 0, "timelines": [{"id": timeline_id, "name": "时间线01", "create_time": now,
                                               "update_time": now, "is_marked_delete": False}]}
        local_materials = []
        for mat in content["materials"]["videos"] + content["materials"]["audios"]:
            local_materials.append({"id": new_id(), "file_Path": mat["path"], "extra_info": Path(mat["path"]).name,
                                    "duration": mat["duration"], "width": mat.get("width", 0), "height": mat.get("height", 0),
                                    "metetype": "video" if mat["type"] == "video" else "music", "type": 0, "item_source": 1,
                                    "create_time": 0, "import_time": now // 1_000_000, "import_time_ms": now // 1000,
                                    "roughcut_time_range": timerange(0, mat["duration"]),
                                    "sub_time_range": {"start": -1, "duration": -1}, "md5": "", "enter_from": 0,
                                    "ai_group_type": "", "material_color_tag": ""})
        meta = {"draft_id": draft_id, "draft_name": plan["name"], "draft_fold_path": delivery.as_posix(),
                "draft_root_path": delivery.parent.as_posix(), "draft_removable_storage_device": "",
                "draft_cover": "", "draft_deeplink_url": "", "draft_is_invisible": False,
                "draft_need_rename_folder": False, "draft_new_version": "", "draft_type": "",
                "draft_materials": [{"type": 0, "value": local_materials}] +
                                   [{"type": kind, "value": []} for kind in (1, 2, 3, 6, 7, 8)],
                "draft_materials_copied_info": [], "draft_segment_extra_info": [],
                "draft_timeline_materials_size_": sum(x["size"] for x in files),
                "tm_draft_create": now, "tm_draft_modified": now, "tm_draft_removed": 0,
                "tm_duration": info["duration_us"]}
        for relative in mirror_paths(timeline_id):
            write_json(staging / relative, content)
        write_json(staging / "Timelines/project.json", project)
        write_json(staging / "draft_meta_info.json", meta)
        write_json(staging / "timeline_layout.json", {"dockItems": [{"dockIndex": 0, "ratio": 1,
                   "timelineIds": [timeline_id], "timelineNames": ["时间线01"]}], "layoutOrientation": 1})
        write_json(staging / "common_attachment/attachment_id_mapping.json",
                   {"id_mapping": {"mapping": [], "next_index": 1000, "version": "1.0.0"}})
        write_json(staging / "common_attachment/attachment_pc_timeline.json",
                   {"reference_lines_config": {"horizontal_lines": [], "vertical_lines": [],
                                               "is_lock": False, "is_visible": False}, "safe_area_type": 0})
        write_json(staging / "plan.json", normalized)
        write_json(staging / "native_manifest.json", {"adapter": ADAPTER_VERSION, "delivery_path": delivery.as_posix(),
                   "draft_id": draft_id, "project_id": project_id, "timeline_id": timeline_id,
                   "duration_us": info["duration_us"], "files": files, "plan_sha256": sha256(staging / "plan.json"),
                   "app_open_verified": False, "warnings": ["Must be opened and reviewed in CapCut 9.4 before acceptance"] +
                       ([] if all(k in font_paths for k in plan.get("captions", {}) if plan["captions"][k]) else
                        ["Some subtitle fonts use application defaults; Thai glyph appearance needs app verification"])})
        report = validate_package(staging, ffprobe)
        write_json(staging / "validation.json", report)
        require(not output.exists(), "Output was created concurrently; refusing to overwrite")
        staging.rename(output)
        return report
    finally:
        if staging.exists():
            # Only this process's freshly allocated staging directory is ever removed.
            require(staging.parent == output.parent and staging.name.startswith(".native-stage-"), "Unsafe staging cleanup")
            shutil.rmtree(staging)


def mirror_paths(timeline_id):
    return [f"{prefix}{name}" for prefix in ("", f"Timelines/{timeline_id}/")
            for name in ("draft_content.json", "draft_content.json.bak", "template-2.tmp")]


def validate_package(package, ffprobe):
    package = Path(package).resolve()
    manifest = read_json(package / "native_manifest.json")
    require(sha256(package / "plan.json") == manifest["plan_sha256"], "Rebuild plan was changed")
    plan = read_json(package / "plan.json")
    require(manifest["adapter"] == ADAPTER_VERSION or
            (manifest["adapter"] == LEGACY_ADAPTER_VERSION and plan.get("schema_version", 1) == 1),
            "Unsupported adapter")
    info = inspect_plan(plan, package, ffprobe)
    content = read_json(package / "draft_content.json")
    meta = read_json(package / "draft_meta_info.json")
    project = read_json(package / "Timelines/project.json")
    tid = manifest["timeline_id"]
    require(content["id"] == project["main_timeline_id"] == project["timelines"][0]["id"] == tid,
            "Timeline IDs disagree")
    require(meta["draft_id"] == manifest["draft_id"] and project["id"] == manifest["project_id"], "Project IDs disagree")
    require(len({tid, meta["draft_id"], project["id"]}) == 3, "Project/draft/timeline IDs must be distinct")
    require(content["duration"] == meta["tm_duration"] == manifest["duration_us"] == info["duration_us"], "Duration mismatch")
    canonical = (package / "draft_content.json").read_bytes()
    for relative in mirror_paths(tid):
        require((package / relative).read_bytes() == canonical, "Native timeline mirror mismatch")
    delivery = Path(manifest["delivery_path"])
    known_paths = {}
    for item in manifest["files"]:
        path = (package / item["relative_path"]).resolve()
        require(path.is_relative_to(package / "media"), "Media reference escapes package")
        require(path.is_file() and sha256(path) == item["sha256"] and path.stat().st_size == item["size"], "Packaged media mismatch")
        known_paths[(delivery / item["relative_path"]).as_posix()] = path
    material_ids = set()
    all_ids = {tid, meta["draft_id"], project["id"]}

    def unique(value):
        require(isinstance(value, str), "Missing native ID")
        try:
            uuid.UUID(value)
        except (ValueError, AttributeError) as exc:
            raise PlanError("Invalid native UUID") from exc
        require(value not in all_ids, "Duplicate native ID")
        all_ids.add(value)

    materials = {}
    for group in content["materials"].values():
        for mat in group:
            unique(mat["id"]); material_ids.add(mat["id"]); materials[mat["id"]] = mat
            if mat.get("unique_id"):
                unique(mat["unique_id"])
            if mat.get("path"):
                require(mat["path"] in known_paths, "External or missing native media path")
            if mat.get("font_path"):
                require(mat["font_path"] in known_paths, "External native font path")
    require([x["type"] for x in content["tracks"]] ==
            ["text"] * len([k for k in ("zh", "th") if plan.get("captions", {}).get(k)]) + ["video", "audio"],
            "Unexpected track order")
    for tr in content["tracks"]:
        unique(tr["id"])
        previous_end = 0
        for seg in tr["segments"]:
            unique(seg["id"])
            require(seg["material_id"] in material_ids, "Missing segment material")
            require(all(x in material_ids for x in seg["extra_material_refs"]), "Missing segment auxiliary material")
            target = seg["target_timerange"]
            start, end = target["start"], target["start"] + target["duration"]
            require(start >= previous_end and end <= content["duration"] and target["duration"] > 0,
                    "Native segment overlap or duration invalid")
            previous_end = end
            if seg["source_timerange"] is not None:
                src, mat = seg["source_timerange"], materials[seg["material_id"]]
                require(src["start"] >= 0 and src["start"] + src["duration"] <= mat["duration"], "Native source range invalid")
    video_tr = next(x for x in content["tracks"] if x["type"] == "video")
    audio_tr = next(x for x in content["tracks"] if x["type"] == "audio")
    require(len(video_tr["segments"]) == len(plan["video_segments"]), "Native video segment count mismatch")
    require(len(audio_tr["segments"]) == len(plan.get("audio_rows", [])), "Native audio row count mismatch")
    for seg, row in zip(video_tr["segments"], plan["video_segments"]):
        require(seg["source_timerange"] == timerange(row["source_start_us"], row["source_end_us"]) and
                seg["target_timerange"] == timerange(row["target_start_us"], row["target_end_us"]), "Native video timing differs from plan")
        require(seg["volume"] == 0 and seg["visible"] is True, "Original reference must be visible and muted")
        declaration = plan["sources"][row["source_id"]] if plan.get("schema_version", 1) == 2 else plan["source"]
        require(materials[seg["material_id"]]["path"] == (delivery / declaration["path"]).as_posix(),
                "Video material differs from declared source")
        require(math.isclose(seg["speed"], seg["source_timerange"]["duration"] / seg["target_timerange"]["duration"]), "Video speed differs from plan")
        speed_refs = [materials[key] for key in seg["extra_material_refs"] if materials[key].get("type") == "speed"]
        require(len(speed_refs) == 1 and math.isclose(speed_refs[0]["speed"], seg["speed"]),
                "Video speed auxiliary material differs from plan")
    for seg, row, wav in zip(audio_tr["segments"], plan.get("audio_rows", []), info["audio"]):
        require(seg["source_timerange"] == timerange(0, wav["duration_us"]) and seg["speed"] == 1.0 and
                seg["target_timerange"] == timerange(row["target_start_us"], row["target_end_us"]), "Voiceover altered or misplaced")
        require(materials[seg["material_id"]]["path"] == (delivery / row["path"]).as_posix(), "Voiceover material mapping differs from plan")
        speed_refs = [materials[key] for key in seg["extra_material_refs"] if materials[key].get("type") == "speed"]
        require(len(speed_refs) == 1 and speed_refs[0]["speed"] == 1.0, "Voiceover speed auxiliary material altered")
    text_tracks = iter(x for x in content["tracks"] if x["type"] == "text")
    for language in ("zh", "th"):
        rows = plan.get("captions", {}).get(language, [])
        if not rows:
            continue
        tr = next(text_tracks)
        require(len(tr["segments"]) == len(rows), "Caption count mismatch")
        for seg, row in zip(tr["segments"], rows):
            mat = materials[seg["material_id"]]
            require(json.loads(mat["content"])["text"] == row["text"] and
                    seg["target_timerange"] == timerange(row["start_us"], row["end_us"]) and
                    seg["visible"] == (language == "th"), "Caption changed or visibility incorrect")
            require(seg["clip"]["transform"]["y"] == caption_y(row, plan), "Caption vertical position differs from plan")
    for local in meta["draft_materials"][0]["value"]:
        unique(local["id"]); require(local["file_Path"] in known_paths, "External metadata material path")
    for field in ("platform", "last_modified_platform"):
        require(content[field] == platform(), "Unexpected device or platform identity")
    require(meta["draft_fold_path"] == delivery.as_posix() and meta["draft_root_path"] == delivery.parent.as_posix(), "Metadata path mismatch")
    return {"status": "static_checks_passed", "adapter": ADAPTER_VERSION,
            "video_segments": len(video_tr["segments"]), "audio_rows": len(audio_tr["segments"]),
            "captions": sum(len(t["segments"]) for t in content["tracks"] if t["type"] == "text"),
            "duration_us": content["duration"], "media_files": len(known_paths),
            "source_sha256": plan["source"]["sha256"], "app_open_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    builder = sub.add_parser("build")
    builder.add_argument("--plan", required=True); builder.add_argument("--output", required=True)
    builder.add_argument("--delivery-path")
    checker = sub.add_parser("validate"); checker.add_argument("--package", required=True)
    for command in (builder, checker):
        command.add_argument("--ffprobe", default="ffprobe")
    args = parser.parse_args()
    if args.action == "build":
        result = build(read_json(args.plan), args.output, args.ffprobe,
                       base_dir=Path(args.plan).resolve().parent, delivery_path=args.delivery_path)
    else:
        result = validate_package(args.package, args.ffprobe)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
