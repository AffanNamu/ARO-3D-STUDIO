#!/bin/bash
# One GPU test (Dec 22): file-return check FIRST, then setup, cut-out (checked by eye), TRELLIS.2 STANDARD, ARO keep route, renders,
# every output locked with the one-time key K2 and served on port 8080 under /w/serve/$R. Env: K2 (output key), R (random path).
set -x
mkdir -p /w/log /w/out /w/models /w/serve/$R
apt-get update -qq && apt-get install -y -qq git curl openssl libxrender1 libxi6 libxkbcommon0 libsm6 libgl1 libxfixes3 libxxf86vm1 libegl1 > /dev/null
lock() { openssl enc -aes-256-cbc -pbkdf2 -in "$1" -out "/w/serve/$R/$2.enc" -pass env:K2; }
date -u > /tmp/hello.txt && lock /tmp/hello.txt hello.txt
(cd /w/serve && nohup python3 -m http.server 8080 > /w/log/serve.log 2>&1 &)
echo SERVE_READY
git clone -q -b phase2/mesh-doctor https://github.com/AffanNamu/ARO-3D-STUDIO.git /w/aro && git -C /w/aro log --oneline -1
sed -i -e 's#^git clone -q -b v0.4.0 https://github.com/NVlabs/nvdiffrast.*#echo skip-nvdiffrast#' \
       -e 's#^git clone -q -b renderutils.*#echo skip-nvdiffrec#' -e 's#, nvdiffrast.torch; print#; print#' /w/lab/setup_trellis.sh
bash /w/lab/setup_trellis.sh > /w/log/trellis_setup.log 2>&1 &
SETUP=$!
python -m pip install -q "huggingface_hub>=0.34,<1" && python /w/lab/dl2.py > /w/log/download.log 2>&1
wait $SETUP
for d in /tmp/ext/CuMesh /tmp/ext/FlexGEMM /w/TRELLIS.2; do echo "== $d"; head -3 $d/LICENSE* 2>/dev/null; done > /w/log/licences.log
pip show utils3d flash-attn 2>/dev/null | grep -E "^(Name|License)" >> /w/log/licences.log
. /w/vt/bin/activate
(pip install -q --target /w/bpy bpy==5.0.1 > /w/log/bpy.log 2>&1 &)
pip install -q -r /w/aro/requirements.txt xatlas "rembg>=2.0.60" onnxruntime-gpu > /w/log/aro_reqs.log 2>&1
pip install -q -e /w/aro --no-deps >> /w/log/aro_reqs.log 2>&1
cd /w/aro && python -c "
from PIL import Image
from aro_studio.imaging.preprocess import PreprocessOptions, preprocess
p = preprocess(Image.open('/w/in/keke.png'), PreprocessOptions(output_size=1024))
(p.rgba if getattr(p, 'rgba', None) is not None else p.image).save('/w/out/cut.png')
print('CUT', [s for s in p.steps if s.get('step') == 'background_removal'])
" > /w/log/cut.log 2>&1
lock /w/out/cut.png cut.png
echo CUT_READY
while [ ! -f /w/GO ]; do sleep 3; done
cd /w/aro && python /w/lab/gen_raw.py /w/out/cut.png /w/out STANDARD > /w/log/gen.log 2>&1
lock /w/out/raw.glb raw.glb; lock /w/log/gen.log gen.log
echo RAW_DONE
while [ ! -f /w/bpy/bpy/__init__.py ]; do sleep 3; done
python /w/lab/post2.py /w/out > /w/log/post.log 2>&1
[ -f /w/out/e2e/studio-model.glb ] && lock /w/out/e2e/studio-model.glb studio-model.glb
for f in /w/out/facts.json /w/out/e2e.log /w/log/licences.log /w/log/post.log; do [ -f "$f" ] && lock "$f" "$(basename "$f")"; done
for f in /w/out/raw_r/*.png; do lock "$f" "raw-$(basename "$f")"; done
for f in /w/out/e2e/renders/*.png; do lock "$f" "fin-$(basename "$f")"; done
ls /w/serve/$R > /w/serve/$R/LIST
echo ALL_SERVED
