import math
from pathlib import Path

SAMPLING_VERSION = 'nearest-pts-v1'


def sample_frames(frames, segments, count=3, tolerance=.05):
    targets = sorted((segment['start']+(segment['end']-segment['start'])*(slot+1)/(count+1), index, slot)
                     for index, segment in enumerate(segments) for slot in range(count))
    previous = None
    cursor = 0

    def choose(target, index, slot, candidates):
        segment = segments[index]
        eligible = [item for item in candidates if item is not None
                    and segment['start']-1e-6 <= item[0] < segment['end']]
        if not eligible:
            raise RuntimeError(f'代表帧无可解码候选：segment={index+1}, target={target:.6f}s')
        timestamp, frame = min(eligible, key=lambda item: abs(item[0]-target))
        error = abs(timestamp-target)
        if error > tolerance+1e-6:
            raise RuntimeError(f'代表帧时间偏差超限：segment={index+1}, target={target:.6f}s, actual={timestamp:.6f}s, tolerance={tolerance:.6f}s')
        return index, slot, frame, {'target':target,'actual':timestamp,'error':error,'tolerance':tolerance}

    for timestamp, frame in frames:
        if not math.isfinite(timestamp) or (previous is not None and timestamp < previous[0]):
            raise RuntimeError('视频PTS缺失或不单调，隔离此源')
        current = (timestamp, frame)
        while cursor < len(targets) and timestamp >= targets[cursor][0]:
            target, index, slot = targets[cursor]
            yield choose(target, index, slot, [previous,current])
            cursor += 1
        previous = current
        if cursor == len(targets):
            return
    while cursor < len(targets):
        target, index, slot = targets[cursor]
        yield choose(target, index, slot, [previous])
        cursor += 1


def extract_frames(video, segments, directory, count=3):
    import av
    from PIL import Image

    if not segments:
        raise RuntimeError('没有有效分镜，不允许作为成功源')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for segment in segments:
        segment['frames'] = []
        segment['frame_samples'] = []
    with av.open(str(video)) as container:
        stream = container.streams.video[0]
        stream.thread_type = 'AUTO'
        origin = float((stream.start_time or 0)*stream.time_base)
        rate = float(stream.average_rate or 30)
        tolerance = min(.15, max(.02, 1.5/rate)) if rate > 0 else .05

        def decoded():
            for frame in container.decode(stream):
                if frame.time is None:
                    raise RuntimeError('视频帧缺少PTS，隔离此源')
                yield float(frame.time)-origin, frame

        for index, slot, frame, timing in sample_frames(decoded(), segments, count, tolerance):
            image = frame.to_image().convert('RGB')
            image.thumbnail((640,640), Image.Resampling.LANCZOS)
            target = directory/f'S{index+1:04d}_F{slot+1}.jpg'
            image.save(target, quality=88)
            segments[index]['frames'].append(str(target))
            segments[index]['frame_samples'].append(timing)
    for segment in segments:
        distinct = len({sample['actual'] for sample in segment['frame_samples']})
        segment['frame_quality'] = 'ok' if distinct == count else 'representative_frame_exception'
