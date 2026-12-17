ARG OCR_BACKEND=cpu
FROM python:3.14-slim-bookworm AS cpu
FROM pytorch/pytorch:2.15.0-cuda13.2-cudnn9-runtime@sha256:924707fa828f821c9a82d987b405675df6369eee5ce368aece6757b025ffcde5 AS cuda

FROM cpu AS invoice
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-fra \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 app
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install -r requirements.txt
COPY app app
USER 10001
EXPOSE 8002
CMD ["python", "-m", "uvicorn", "app.invoice_api:app", "--host", "0.0.0.0", "--port", "8002"]

FROM ${OCR_BACKEND}

ARG OCR_BACKEND
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-fra \
    && if [ "${OCR_BACKEND}" = "cuda" ]; then \
        apt-get install -y --no-install-recommends python3-venv \
        && python -m venv --system-site-packages /opt/ocr-venv; \
    fi \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 app

ENV PATH="/opt/ocr-venv/bin:${PATH}"
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install -r requirements.txt
COPY requirements-ocr.txt .

RUN if [ "${OCR_BACKEND}" = "cpu" ]; then \
        python -m pip install --index-url https://download.pytorch.org/whl/cpu 'torch==2.15.0+cpu' 'torchvision==0.29.2+cpu'; \
    else \
        python -c "import torch, torchvision; assert torch.__version__.split('+')[0] == '2.15.0'; assert torchvision.__version__.split('+')[0] == '0.29.2'; assert torch.version.cuda == '13.2'"; \
    fi \
    && python -m pip install -r requirements-ocr.txt \
    && install -d -o 10001 -g 10001 /models/glm-ocr

COPY app app

USER 10001
EXPOSE 8001
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
