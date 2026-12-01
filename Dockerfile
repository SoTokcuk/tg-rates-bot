FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .
COPY bot ./bot

ENV DB_PATH=/data/rates.db
VOLUME /data

CMD ["python", "main.py"]
