FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false LANGSMITH_TRACING=false \
    LANGCHAIN_TRACING_V2=false OTEL_SDK_DISABLED=true DO_NOT_TRACK=1
WORKDIR /srv/sentinel
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt && python -m pip check
RUN useradd --create-home --uid 10001 sentinel && chown sentinel:sentinel /srv/sentinel
COPY app/ app/
COPY simulator.py .
COPY deploy/demo.py deploy/demo.py
USER sentinel
