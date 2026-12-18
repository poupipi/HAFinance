FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HAFINANCE_DATA_DIR=/data

WORKDIR /opt/hafinance

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /opt/hafinance/requirements.txt
RUN pip install --no-cache-dir -r /opt/hafinance/requirements.txt

COPY app /opt/hafinance/app
COPY run.sh /opt/hafinance/run.sh
RUN sed -i 's/\r$//' /opt/hafinance/run.sh && chmod +x /opt/hafinance/run.sh

EXPOSE 8099

CMD ["/opt/hafinance/run.sh"]
