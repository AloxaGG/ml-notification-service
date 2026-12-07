# Образ сервиса уведомлений. Состояние (сообщения и реестр обработанных
# message_id) хранится в /app/var — к этому каталогу подключается том.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/var

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
RUN mkdir -p /app/var/messages

EXPOSE 8001

# Журнал пишет само приложение (JSON Lines), поэтому access-лог uvicorn отключён
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001", "--no-access-log"]
