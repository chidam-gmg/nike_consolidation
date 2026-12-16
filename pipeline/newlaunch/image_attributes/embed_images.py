"""Image fingerprints (unit length) with CLIP ViT-B-32 (v1's model) and SigLIP base (from Kathi's notebook), on the
same prepared images. Usage: python embed_images.py <out_dir> <img_dir> [<img_dir> ...]
Writes <out_dir>/emb_<model>.parquet (parent, embedding, model)."""
import glob, os, sys, time

import numpy as np
import pandas as pd
import torch
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import prep as P

OUT, DIRS = sys.argv[1], sys.argv[2:]
files = {os.path.splitext(os.path.basename(f))[0]: f for d in DIRS for f in glob.glob(f"{d}/*") if f.endswith((".jpg", ".png"))}
ids = sorted(files)
imgs = {p: P.prepare(Image.open(files[p]), size=224) for p in ids}


def run(name, encode, batch=64):
    t, out = time.time(), []
    with torch.no_grad():
        for i in range(0, len(ids), batch):
            e = encode([imgs[p] for p in ids[i:i + batch]]).float()
            out.append(torch.nn.functional.normalize(e, dim=-1).numpy())
    E = np.concatenate(out)
    pd.DataFrame({"parent": ids, "embedding": list(E.astype(np.float32)), "model": name}).to_parquet(f"{OUT}/emb_{name}.parquet")
    print(f"{name}: {len(ids):,} images, size {E.shape[1]}, {time.time() - t:.0f}s", flush=True)


import open_clip
m, _, pre = open_clip.create_model_and_transforms("ViT-B-32", pretrained="laion2b_s34b_b79k")
m.eval()
run("clip-vit-b-32-laion2b", lambda ims: m.encode_image(torch.stack([pre(x) for x in ims])))

from transformers import AutoImageProcessor, AutoModel
proc = AutoImageProcessor.from_pretrained("google/siglip-base-patch16-224")
sm = AutoModel.from_pretrained("google/siglip-base-patch16-224").eval()


def siglip(ims):
    o = sm.get_image_features(**proc(images=ims, return_tensors="pt"))
    return o if isinstance(o, torch.Tensor) else o.pooler_output


run("siglip-base-patch16-224", siglip)
