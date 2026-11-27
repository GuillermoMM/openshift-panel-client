FROM quay.io/openshift/origin-cli:4.19 AS openshift-cli

FROM python:3.13-slim
COPY --from=openshift-cli /usr/bin/oc /usr/local/bin/oc
WORKDIR /app
COPY server.py traffic.py app.js style.css index.html nad.html cnd.html deploy.html traffic.html ./
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    PANEL_BIND=0.0.0.0 \
    PANEL_PORT=8765 \
    PANEL_TRAFFIC_STATE_FILE=/state/traffic.sqlite3
USER 10001:10001
EXPOSE 8765
CMD ["python3", "server.py"]
