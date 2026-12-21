import time
from huggingface_hub import snapshot_download
t = time.time(); M = "/w/models"
jobs = [
  ("microsoft/TRELLIS.2-4B", None, None),
  ("microsoft/TRELLIS-image-large", None, ["ckpts/ss_dec_conv3d_16l8_fp16*", "pipeline.json"]),
  ("camenduru/dinov3-vitl16-pretrain-lvd1689m", "3c276edd87d6f6e569ff0c4400e086807d0f3881", None),
  ("ZhengPeng7/BiRefNet", None, None),
]
for repo, rev, pat in jobs:
    snapshot_download(repo, revision=rev, allow_patterns=pat, local_dir=f"{M}/{repo}")
    print("OK", repo, round(time.time() - t), flush=True)
print("DOWNLOADS_DONE", flush=True)
