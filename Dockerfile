FROM python:3.13-alpine
COPY updater.py /app/updater.py
RUN chmod 0755 /app && chmod 0444 /app/updater.py
USER 65534:65534
CMD ["python", "-Bu", "/app/updater.py"]
