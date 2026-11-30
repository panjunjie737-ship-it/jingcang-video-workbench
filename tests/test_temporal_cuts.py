"""Real decoder/detector regression in the already-installed engine runtime."""
import subprocess
from pathlib import Path
from workbench.service import settings

def test_adaptive_temporal_cut_evidence_on_real_frames(tmp_path):
    script=r'''
import av,numpy as np,sys
from pathlib import Path
from workbench.material_visual_worker import extract
root=Path(sys.argv[1]);video=root/'cuts.mp4'
with av.open(str(video),'w') as c:
 s=c.add_stream('mpeg4',rate=30);s.width=320;s.height=180;s.pix_fmt='yuv420p'
 for n in range(90):
  arr=np.zeros((180,320,3),dtype=np.uint8);arr[:,:,n//30]=210
  for packet in s.encode(av.VideoFrame.from_ndarray(arr,format='rgb24')):c.mux(packet)
 for packet in s.encode():c.mux(packet)
frames,cuts=extract(video,root,'synthetic')
adaptive=[x for x in cuts if x.get('detector')=='adaptive']
assert len(adaptive)==2,cuts
assert abs(adaptive[0]['time']-1)<.04 and abs(adaptive[1]['time']-2)<.04,adaptive
assert len(frames)==5
'''
    result=subprocess.run([str(settings()['engine_python']),'-c',script,str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,timeout=60)
    assert result.returncode==0,result.stderr
