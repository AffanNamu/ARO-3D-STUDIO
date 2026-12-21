#!/bin/bash
# TRELLIS.2 evaluation env (venv on top of the image's torch 2.6 / cu124). Logs to /w/log/trellis_setup.log
set -ex
export TORCH_CUDA_ARCH_LIST="8.6" MAX_JOBS=8
cd /w
python -m venv --system-site-packages /w/vt
. /w/vt/bin/activate
pip install -q imageio imageio-ffmpeg tqdm easydict opencv-python-headless ninja trimesh "transformers==4.57.1" pandas lpips zstandard kornia timm onnxruntime "huggingface_hub>=0.34,<1"
pip install -q git+https://github.com/EasternJournalist/utils3d.git@9a4eb15e4021b67b12c460c7057d642626897ec8
git clone -q https://github.com/microsoft/TRELLIS.2.git /w/TRELLIS.2 && cd /w/TRELLIS.2 && git checkout -q 75fbf0183001ed9876c8dbb35de6b68552ee08bd && git submodule update --init --recursive -q
pip install -q flash-attn==2.7.3 --no-build-isolation || echo FLASH_ATTN_FAILED
mkdir -p /tmp/ext
git clone -q -b v0.4.0 https://github.com/NVlabs/nvdiffrast.git /tmp/ext/nvdiffrast && pip install -q /tmp/ext/nvdiffrast --no-build-isolation
git clone -q -b renderutils https://github.com/JeffreyXiang/nvdiffrec.git /tmp/ext/nvdiffrec && pip install -q /tmp/ext/nvdiffrec --no-build-isolation || echo NVDIFFREC_FAILED
git clone -q --recursive https://github.com/JeffreyXiang/CuMesh.git /tmp/ext/CuMesh && pip install -q /tmp/ext/CuMesh --no-build-isolation
git clone -q --recursive https://github.com/JeffreyXiang/FlexGEMM.git /tmp/ext/FlexGEMM && pip install -q /tmp/ext/FlexGEMM --no-build-isolation
cp -r /w/TRELLIS.2/o-voxel /tmp/ext/o-voxel && pip install -q /tmp/ext/o-voxel --no-build-isolation
python -c "import cumesh, flex_gemm, o_voxel, nvdiffrast.torch; print('TRELLIS_DEPS_OK')"
echo TRELLIS_SETUP_DONE
