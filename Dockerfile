FROM python:3.12-slim
WORKDIR /app
# the lock pins every package and its hash; regenerate it with uv (see README, Dependencies)
COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock
COPY . .
ENV DATA_DIR=/data
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
