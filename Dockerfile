FROM python:3.12-slim
WORKDIR /app
COPY bot.py catalog.json ./
ENV PYTHONUNBUFFERED=1
CMD ["python", "bot.py"]
