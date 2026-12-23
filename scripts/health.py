"""Local-only liveness check. No redirects or environment proxies."""
import http.client
import json
import os
import sys

port = int(os.getenv("AI_RAG_LITE_PORT") or os.getenv("PORT") or "8080")
client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
try:
    client.request("GET", "/health")
    response = client.getresponse()
    if response.status != 200 or json.loads(response.read(256)) != {"status": "ok"}:
        sys.exit("Health check failed")
    print("ok")
except (OSError, ValueError, http.client.HTTPException):
    sys.exit("Health check failed")
finally:
    client.close()
