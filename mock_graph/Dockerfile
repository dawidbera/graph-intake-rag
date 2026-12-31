FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir fastapi>=0.115.0 uvicorn[standard]>=0.32.0 pydantic>=2.9.0

COPY app.py ./

EXPOSE 8090

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8090"]
