"""Hash-bound representative frames for imported clips without bridge plans."""
import hashlib
import json
import math
from pathlib import Path
from .frames import extract_frames, SAMPLING_VERSION
from .service import atomic_json, file_hash

METHOD = 'managed-clip-three-frames-v1'

def material_frames(asset, root):
    duration = asset.get('actual_duration')
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        raise ValueError('Invalid clip duration')
    video = Path(asset['path'])
    if file_hash(video) != asset['sha256']:
        raise ValueError('Material content changed before sampling')
    identity = [METHOD, SAMPLING_VERSION, asset['sha256'], duration]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    folder = Path(root)/'visual-match-frames'/key
    manifest = folder/'samples.json'
    if manifest.is_file():
        try:
            value = json.loads(manifest.read_text(encoding='utf-8'))
            records = value['frames']
            paths = [(folder/r['path']).resolve() for r in records]
            if (value['identity'] == identity and len(paths) == 3 and len(set(paths)) == 3
                and len({r['actual'] for r in records}) == 3
                and all(0 <= r['actual'] < duration for r in records)
                and all(p.is_relative_to(folder.resolve()) and p.is_file() and file_hash(p) == r['sha256']
                        for p, r in zip(paths, records))):
                return [str(p) for p in paths]
        except (OSError, ValueError, TypeError, KeyError):
            pass  # Only this derived frame cache is rebuilt.
    rows = [{'start':0, 'end':duration}]
    extract_frames(video, rows, folder, 3)
    row = rows[0]
    paths = [Path(p).resolve() for p in row['frames']]
    times = [r['actual'] for r in row['frame_samples']]
    if (len(paths) != 3 or len(set(paths)) != 3 or len(set(times)) != 3 or row.get('frame_quality') != 'ok'
        or any(not math.isfinite(t) or not 0 <= t < duration for t in times)
        or any(not p.is_relative_to(folder.resolve()) for p in paths)):
        raise ValueError('Three distinct in-range video frames are required')
    if file_hash(video) != asset['sha256']:
        raise ValueError('Material content changed during sampling')
    atomic_json(manifest, {'identity':identity, 'frames':[
        {'path':p.relative_to(folder.resolve()).as_posix(),'sha256':file_hash(p),'actual':t}
        for p,t in zip(paths,times)]})
    return [str(p) for p in paths]
