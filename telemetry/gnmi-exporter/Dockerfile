FROM ghcr.io/openconfig/gnmic:0.50.0 AS gnmic-bin
FROM python:3.14-slim

COPY --from=gnmic-bin /app/gnmic /usr/local/bin/gnmic
RUN pip install --no-cache-dir pyyaml
WORKDIR /app
COPY gnmi_exporter.py .
CMD ["python", "gnmi_exporter.py"]
