"""Build script for the optional C chromawave extension.

Usage:
    python setup_ext.py build_ext --inplace
"""
from setuptools import setup, Extension

ext = Extension(
    "framemark._chroma_c",
    sources=["framemark/src/chroma_decode.c"],
    libraries=["z"],
    extra_compile_args=["-O3", "-march=native", "-ffast-math"],
)

setup(name="framemark-c-ext", ext_modules=[ext], packages=[])
