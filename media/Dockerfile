FROM python:3.13-alpine
RUN apk add --no-cache ffmpeg && mkdir -m 1777 /cache /config
COPY server.py /app/server.py
COPY static /app/static
COPY ps5/nas-media.elf /app/ps5/nas-media.elf
RUN chmod -R a+rX /app
USER 65534:65534
EXPOSE 8380
CMD ["python", "-Bu", "/app/server.py"]
