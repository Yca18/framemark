#!/usr/bin/env python3
"""Full-frame vs tiled perceptual hashes under occlusion (docs/threat-model-adoption.md, §4).

Compares every 5th frame of REFERENCE (the as-signed video) with the same frame of each
RENDITION (same frame count and order, any size): the 256-bit pHash framemark signs today,
and a 4x4 grid of 64-bit tile pHashes (share of tiles within 10 bits). Analysis only.

    python scripts/probe_tile_hash.py as_signed.mp4 screencap_crop.mp4 screencap_overlay_crop.mp4
"""
import sys, cv2, numpy as np, imagehash
from PIL import Image
def frames(p):
    c=cv2.VideoCapture(p); out=[]
    while True:
        ok,f=c.read()
        if not ok: break
        out.append(f[:,:,::-1])
    return out
def full(f): return imagehash.phash(Image.fromarray(f),hash_size=16)
def tiles(f,g=4):
    f=cv2.resize(np.ascontiguousarray(f),(640,360)); h,w=f.shape[:2]
    return [imagehash.phash(Image.fromarray(f[i*h//g:(i+1)*h//g, j*w//g:(j+1)*w//g])) for i in range(g) for j in range(g)]
ref=frames(sys.argv[1])
for p in sys.argv[2:]:
    x=frames(p); n=min(len(ref),len(x)); d=[];t=[]
    for i in range(0,n,5):
        d.append(full(ref[i])-full(x[i]))
        a,b=tiles(ref[i]),tiles(x[i]); t.append(np.mean([ (u-v)<=10 for u,v in zip(a,b)]))
    print(f"{p.split('/')[-1]}: full pHash-256 median dist {int(np.median(d))} (threshold 12); 4x4 tiles (64-bit, thr 10) matching: median {np.median(t):.0%}, min {min(t):.0%}")
