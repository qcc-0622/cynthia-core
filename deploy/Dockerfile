# Build on top of the existing Gateway image. Keep its working directory and static assets.
ARG GATEWAY_IMAGE
FROM ${GATEWAY_IMAGE}
COPY requirements.txt /opt/ccr/requirements.txt
RUN python -m pip install --no-cache-dir --target=/opt/ccr/lib -r /opt/ccr/requirements.txt
COPY cynthia /opt/ccr/cynthia
COPY gateway_lab /opt/ccr/gateway_lab
ENV PYTHONPATH=/opt/ccr:/opt/ccr/lib PYTHONDONTWRITEBYTECODE=1 CYNTHIA_CONFIG=/run/ccr/config.json
ENTRYPOINT ["python","-m","uvicorn","gateway_lab.launch:factory","--factory","--host","0.0.0.0","--port","8765","--workers","1","--no-access-log"]
