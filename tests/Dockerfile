FROM python:3.13-slim
RUN apt-get update -q && apt-get install -qy --no-install-recommends git jq && pip install -q pyyaml
CMD ["python", "-B", "-m", "unittest", "discover", "-s", "/repo/tests"]
