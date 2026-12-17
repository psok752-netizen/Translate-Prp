---
title: Translate Pro
emoji: 🎬
colorFrom: green
colorTo: pink
sdk: gradio
sdk_version: 6.33.0
python_version: "3.10"
app_file: app.py
preload_from_hub:
  - myshell-ai/OpenVoiceV2 converter/config.json,converter/checkpoint.pth fd981100305a0e4291f93a9ad169c6d9f7bed54a
---

# Translate Pro

The Space uses Python 3.10 for OpenVoice compatibility. OpenVoice source is
downloaded from a pinned upstream commit when cloning is first used, and the
public V2 converter checkpoint is preloaded from Hugging Face.

Video processing runs directly in the Space instead of reserving a short-lived
ZeroGPU quota. Demucs and OpenVoice use CUDA automatically when a CUDA GPU is
available and otherwise fall back to CPU.

For `OpenVoice Clone`, store the reference recording in a **private Hugging
Face Dataset**; do not commit it to this public Space repository. In Space
Settings, configure `OPENVOICE_REFERENCE_DATASET` as the dataset repo ID and
`OPENVOICE_REFERENCE_TOKEN` as a secret with read access to that dataset.
`OPENVOICE_REFERENCE_FILENAME` is optional and defaults to
`final_voiceover.wav`. The app downloads and caches the recording privately at
runtime; there is no reference-audio upload control in the app.

OpenVoice V2 is MIT-licensed by MyShell AI.
