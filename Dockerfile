FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web ./
RUN npm run build

FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      tesseract-ocr tesseract-ocr-ron tesseract-ocr-rus tesseract-ocr-ukr tesseract-ocr-deu tesseract-ocr-fra \
      tesseract-ocr-ita tesseract-ocr-spa tesseract-ocr-por tesseract-ocr-pol tesseract-ocr-tur tesseract-ocr-bul \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY assets ./assets
COPY scripts ./scripts
COPY app ./app
# Arabic, CJK and other scripts; without them they are fetched on first use
RUN python scripts/fetch_fonts.py --all
COPY --from=web /web/dist ./web/dist
ENV DATA_DIR=/data PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=8000 TRUSTED_PROXIES=*
RUN useradd -m app && mkdir -p /data && chown app /data
USER app
EXPOSE 8000
CMD ["python", "-m", "app"]
