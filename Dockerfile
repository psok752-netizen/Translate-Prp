FROM python:3.10-slim

# ដំឡើង FFmpeg និង Font ខ្មែរ (Noto Sans Khmer) សម្រាប់ដាក់អក្សររត់លើវីដេអូ
RUN apt-get update && \
    apt-get install -y ffmpeg fonts-noto-core fontconfig && \
    fc-cache -fv && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 7860

CMD ["python", "app.py"]
