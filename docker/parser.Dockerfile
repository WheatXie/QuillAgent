# 解析服务镜像：MinerU CLI 与 HTTP 服务
# 只在这个容器里装 mineru，后端 venv 保持干净
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models/huggingface \
    MINERU_MODEL_SOURCE=huggingface

# pypdfium2 与图像处理需要的系统库
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# torch 走 CPU 版，镜像小一半且不需要显卡
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch torchvision

RUN pip install "mineru[torch]==4.2.3"

WORKDIR /data

EXPOSE 8010

CMD ["mineru-api", "--host", "0.0.0.0", "--port", "8010", "--tier", "basic", "--upload-dir", "/data/mineru-uploads"]
