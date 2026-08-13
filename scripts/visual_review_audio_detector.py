#!/usr/bin/env python3
"""Run the pinned AASIST-L model and print an AI-audio score as JSON."""

import argparse
import hashlib
import importlib.util
import json
import os
import sys
import wave
from pathlib import Path


AASIST_COMMIT = "a04c9863f63d44471dde8a6abcb3b082b07cd1d1"
EXPECTED_SHA256 = {
    "AASIST.py": "9e0d3e80937dd0577beea7883098465a479da23a198ebc0d712abcc59b0bec50",
    "AASIST-L.pth": "814331d088032bb4c3fa61cc014789eadeed464209dd094ab3a2dd6ffbdce27a",
    "AASIST-L.conf": "f1ebeda0eb7e8acd51578b16837f0ccb26c3f4a443ff1765634f6f8904343d3c",
}


def _sha256(path, normalize_newlines=False):
    if normalize_newlines:
        content = Path(path).read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        return hashlib.sha256(content).hexdigest()
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _model_dir():
    configured = os.getenv("VISUAL_REVIEW_AUDIO_MODEL_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parents[1] / "third_party" / "aasist"


def _verified_model_files(model_dir):
    files = {name: model_dir / name for name in EXPECTED_SHA256}
    for name, path in files.items():
        if not path.is_file():
            raise RuntimeError(
                f"缺少 {path}；请重新同步完整更新"
            )
        if _sha256(path, normalize_newlines=name != "AASIST-L.pth") != EXPECTED_SHA256[name]:
            raise RuntimeError(f"{path} 校验失败，请重新运行音频初筛安装脚本")
    return files


def _load_pcm16_wav(path, np):
    with wave.open(str(path), "rb") as source:
        channels = source.getnchannels()
        sample_width = source.getsampwidth()
        sample_rate = source.getframerate()
        compression = source.getcomptype()
        frames = source.readframes(source.getnframes())
    if compression != "NONE" or sample_width != 2:
        raise RuntimeError("音频检测器仅支持 PCM 16-bit WAV")
    if sample_rate != 16000:
        raise RuntimeError(f"音频检测器要求 16000 Hz，当前为 {sample_rate} Hz")
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if samples.size == 0:
        raise RuntimeError("音频样本为空")
    return samples


def _fit_length(samples, length, np):
    if samples.size >= length:
        return samples[:length]
    repeats = (length // samples.size) + 1
    return np.tile(samples, repeats)[:length]


def _load_model():
    try:
        import numpy as np
        import torch
    except ImportError as error:
        raise RuntimeError(
            "缺少 numpy/torch；请先运行 scripts\\setup_visual_review_audio.ps1"
        ) from error

    model_dir = _model_dir()
    files = _verified_model_files(model_dir)
    with open(files["AASIST-L.conf"], "r", encoding="utf-8") as handle:
        config = json.load(handle)

    module_name = "aihub_aasist_model"
    spec = importlib.util.spec_from_file_location(module_name, files["AASIST.py"])
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 AASIST-L 模型代码")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)

    model = module.Model(config["model_config"])
    try:
        state = torch.load(files["AASIST-L.pth"], map_location="cpu", weights_only=True)
    except TypeError:
        state = torch.load(files["AASIST-L.pth"], map_location="cpu")
    model.load_state_dict(state)
    model.eval()
    threads = max(1, min(8, int(os.getenv("VISUAL_REVIEW_AUDIO_THREADS", "4"))))
    torch.set_num_threads(threads)
    return np, torch, model, int(config["model_config"]["nb_samp"])


def detect(audio_path=None, self_test=False):
    np, torch, model, sample_count = _load_model()
    if self_test:
        samples = np.zeros(sample_count, dtype=np.float32)
    else:
        samples = _load_pcm16_wav(audio_path, np)
        samples = _fit_length(samples, sample_count, np)
    tensor = torch.from_numpy(samples).to(dtype=torch.float32).unsqueeze(0)
    with torch.inference_mode():
        _, logits = model(tensor)
        probabilities = torch.softmax(logits, dim=1)[0]
    return {
        "ai_probability": round(float(probabilities[0].item()), 6),
        "real_probability": round(float(probabilities[1].item()), 6),
        "model": "AASIST-L",
        "model_commit": AASIST_COMMIT,
    }


def main():
    parser = argparse.ArgumentParser(description="AI HUB AASIST-L 音频初筛")
    parser.add_argument("audio", nargs="?", type=Path, help="16 kHz PCM WAV 文件")
    parser.add_argument("--self-test", action="store_true", help="加载模型并执行一次自检")
    args = parser.parse_args()
    if not args.self_test and not args.audio:
        parser.error("请提供 WAV 文件，或使用 --self-test")
    if args.audio and not args.audio.is_file():
        parser.error(f"文件不存在：{args.audio}")
    try:
        result = detect(args.audio, self_test=args.self_test)
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
