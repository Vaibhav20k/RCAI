FROM python:3.11-slim
WORKDIR /app
COPY examples/demo-shop/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY examples/demo-shop/ /app/
COPY sdk/python/ /app/sdk/python/
ENV PYTHONUNBUFFERED=1
RUN useradd -m shop && chown -R shop /app
USER shop
