#!/bin/bash
# GPU part ONLY: setup, cut-out (checked by eye before going on), TRELLIS.2 HIGH -> /w/out/raw.glb. The Studio, renders and the comparison
# run afterwards on the CPU outside the pod. Upload to /w/lab: run.sh setup_trellis.sh dl2.py gen_raw.py and /w/in/keke.png.
set -x
mkdir -p /w/log /w/out /w/models
apt-get update -qq && apt-get install -y -qq git curl > /dev/null
git clone -q -b phase2/mesh-doctor https://github.com/AffanNamu/ARO-3D-STUDIO.git /w/aro && git -C /w/aro log --oneline -1
# licence: never build nvdiffrast (NVIDIA research/eval only) or nvdiffrec (non-commercial); the worker blocks nvdiffrast too
sed -i -e 's#^git clone -q -b v0.4.0 https://github.com/NVlabs/nvdiffrast.*#echo skip-nvdiffrast#' \
       -e 's#^git clone -q -b renderutils.*#echo skip-nvdiffrec#' -e 's#, nvdiffrast.torch; print#; print#' /w/lab/setup_trellis.sh
bash /w/lab/setup_trellis.sh > /w/log/trellis_setup.log 2>&1 &
SETUP=$!
python -m pip install -q "huggingface_hub>=0.34,<1" && python /w/lab/dl2.py > /w/log/download.log 2>&1
wait $SETUP
# licence record of what was built (read on the pod, the sources themselves)
for d in /tmp/ext/CuMesh /tmp/ext/FlexGEMM /w/TRELLIS.2; do echo "== $d"; head -3 $d/LICENSE* 2>/dev/null; done > /w/log/licences.log
pip show utils3d flash-attn 2>/dev/null | grep -E "^(Name|License)" >> /w/log/licences.log
. /w/vt/bin/activate
pip install -q -r /w/aro/requirements.txt xatlas "rembg>=2.0.60" onnxruntime-gpu > /w/log/aro_reqs.log 2>&1
pip install -q -e /w/aro --no-deps >> /w/log/aro_reqs.log 2>&1
cd /w/aro && python -c "
from PIL import Image
from aro_studio.imaging.preprocess import PreprocessOptions, preprocess
p = preprocess(Image.open('/w/in/keke.png'), PreprocessOptions(output_size=1024))
p.image.save('/w/out/cut.png')
print('CUT', [s for s in p.steps if s.get('step') == 'background_removal'])
" > /w/log/cut.log 2>&1
echo CUT_READY
while [ ! -f /w/GO ]; do sleep 3; done
cd /w/aro && python /w/lab/gen_raw.py /w/out/cut.png /w/out HIGH > /w/log/gen.log 2>&1
echo RUN_DONE
