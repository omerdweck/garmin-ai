# The load generator and the fake outside world. Separate from the
# application's images, so a change there never changes the measuring tool.
FROM python:3.12-slim
RUN pip install --no-cache-dir aiohttp==3.14.5 cryptography==50.0.0
WORKDIR /loadtest
CMD ["sleep", "infinity"]
