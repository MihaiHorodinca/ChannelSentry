# Multi-arch Dockerfile for ChannelSentry (amd64 + arm64)
# Build: docker buildx build --platform linux/amd64,linux/arm64 -t channelsentry .

FROM python:3.11-slim

LABEL org.opencontainers.image.title="ChannelSentry"
LABEL org.opencontainers.image.description="YouTube channel monitor & AI summarizer"

# Install ffmpeg (required for Whisper fallback path)
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /app

# Copy requirements first for better layer caching
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY . .

# Create directories for mounted volumes
RUN mkdir -p /app/data /app/logs

# Default command: serve (scheduler loop)
ENTRYPOINT ["python", "main.py"]
CMD ["serve"]