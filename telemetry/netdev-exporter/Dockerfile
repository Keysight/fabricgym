FROM python:3.14-slim

WORKDIR /app
COPY netdev_exporter.py .
USER nobody
EXPOSE 9117
CMD ["python", "-u", "netdev_exporter.py"]
