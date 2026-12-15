import os
from pathlib import Path


MODEL_ID = "zai-org/GLM-OCR"
MODEL_REVISION = "2e85a62840ccac27daa451df36c736c4636b8628"
DEFAULT_MODEL_DIR = Path(__file__).resolve().parents[3] / ".models" / "glm-ocr"


def model_directory() -> Path:
    return Path(os.environ.get("GLM_OCR_MODEL_DIR") or DEFAULT_MODEL_DIR)


def download_weights() -> str:
    from huggingface_hub import snapshot_download

    return snapshot_download(
        repo_id=MODEL_ID,
        revision=MODEL_REVISION,
        local_dir=model_directory(),
        allow_patterns=["*.json", "chat_template.jinja", "model.safetensors"],
        token=False,
    )
