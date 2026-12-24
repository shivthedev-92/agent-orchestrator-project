FROM python:3.13-slim

RUN pip install --no-cache-dir httpx anthropic==1.12.1

COPY runner.py /runner.py

ENTRYPOINT ["python", "/runner.py"]
