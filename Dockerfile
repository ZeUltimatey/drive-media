FROM python:3.13-alpine
WORKDIR /app
COPY app/ /app/
ENV PORT=3067 CACHE_DIR=/data/cache PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 3067
CMD ["python", "server.py"]
