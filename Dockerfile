FROM python:3.9-slim

WORKDIR /app

# Copy requirements and install dependencies
COPY server/requirements.txt ./server/
RUN pip install --no-cache-dir -r server/requirements.txt

# Keep the versioned snapshot separate from the persistent /data volume.
COPY server/ ./server/
COPY data/ ./data/
COPY gp_tracker.db ./

# Make startup script executable
RUN chmod +x server/start.sh

# Expose port
EXPOSE 8080

# Run the application
CMD ["./server/start.sh"]
