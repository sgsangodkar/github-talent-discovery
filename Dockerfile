FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8501
# Supply GITHUB_TOKEN (and optionally ANTHROPIC_API_KEY) at run time: docker run -e GITHUB_TOKEN=...
CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
