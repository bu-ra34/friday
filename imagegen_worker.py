"""imagegen.py'nin alt süreç işçisi (train/.venv python'u ile çalışır; torch+diffusers orada).

Girdi: argv[1] = JSON {"mode": "txt2img"|"img2img", "model", "prompt", "width", "height", "steps",
"out", "src", "strength"}. Model sadece yerel önbellekten yüklenir (indirme yok).
Çıkış kodu: 0 tamam, 3 model kurulu değil, 1 diğer hata (stderr'e kısa mesaj).
"""
import json
import sys


def main():
    a = json.loads(sys.argv[1])
    try:
        import torch
        from diffusers import AutoPipelineForImage2Image, AutoPipelineForText2Image
    except ImportError as e:
        print(f"missing package: {e}", file=sys.stderr)
        return 3
    cls = AutoPipelineForImage2Image if a["mode"] == "img2img" else AutoPipelineForText2Image
    try:
        pipe = cls.from_pretrained(a["model"], torch_dtype=torch.float16, variant="fp16", local_files_only=True)
    except (OSError, ValueError) as e:
        print(f"model not installed: {e}", file=sys.stderr)
        return 3
    if torch.cuda.is_available():
        pipe.enable_sequential_cpu_offload()  # VRAM llama-server ile paylaşılıyor: katman katman GPU'ya
    pipe.enable_attention_slicing()
    try:
        pipe.vae.enable_tiling()
    except AttributeError:
        pass
    steps = int(a["steps"])
    if a["mode"] == "img2img":
        from PIL import Image
        src = Image.open(a["src"]).convert("RGB").resize((a["width"], a["height"]))
        strength = float(a.get("strength", 0.5))
        steps = max(steps, int(1 / strength + 0.999))  # turbo: steps*strength >= 1 olmalı
        img = pipe(a["prompt"], image=src, num_inference_steps=steps, strength=strength, guidance_scale=0.0).images[0]
    else:
        img = pipe(a["prompt"], width=a["width"], height=a["height"], num_inference_steps=steps,
                   guidance_scale=0.0).images[0]
    img.save(a["out"])
    print(a["out"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
