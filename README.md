# nvidia-smi-service

[![CI](https://github.com/sebgru/nvidia-smi-service/actions/workflows/ci.yml/badge.svg)](https://github.com/sebgru/nvidia-smi-service/actions/workflows/ci.yml)
[![Coverage](https://codecov.io/gh/sebgru/nvidia-smi-service/graph/badge.svg)](https://codecov.io/gh/sebgru/nvidia-smi-service)
![GitHub](https://img.shields.io/github/license/sebgru/nvidia-smi-service.svg)

A lightweight read-only HTTP API wrapping `nvidia-smi` for containerized agents. Query GPU stats (memory, utilization, temperature, PCIe info) as JSON over HTTP.

Perfect for AI assistants, agentic systems, or monitoring tools that need GPU visibility but can't access `nvidia-smi` directly.

## Quick Start

### docker-compose

```yaml
services:
  nvidia-smi-service:
    build: .
    container_name: nvidia-smi-service
    restart: unless-stopped
    ports:
      - "8765:8765"
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
```

### Docker

```bash
docker build -t nvidia-smi-service .
docker run -d --gpus all -p 8765:8765 --name nvidia-smi-service nvidia-smi-service
```

### Build (optional)

```bash
docker build -t nvidia-smi-service .
```

## API Endpoints

| Endpoint | Description |
|----------|-------------|
| `GET /` | Service info and endpoint list |
| `GET /health` | Health check (reports if nvidia-smi is reachable) |
| `GET /version` | NVIDIA driver + CUDA version |
| `GET /driver` | Loaded vs. installed driver version (`match: false` means the host needs a restart) |
| `GET /gpus` | All GPU stats as JSON array |
| `GET /gpu/{index}` | Single GPU stats (e.g. `/gpu/0`) |
| `GET /processes` | Running GPU processes with PID, name, memory |
| `GET /query?fields=...` | Custom nvidia-smi query fields |

### Example Response: `/gpus`

```json
{
  "ok": true,
  "gpus": [
    {
      "index": 0,
      "name": "NVIDIA GeForce RTX 5060 Ti",
      "pci_bus_id": "00000000:01:00.0",
      "memory_mb": {
        "used": 5078,
        "total": 16311,
        "free": 11233
      },
      "utilization_pct": {
        "gpu": 12,
        "memory": 8
      },
      "temperature_c": 46,
      "power_w": 66.0,
      "pcie": {
        "gen": "5",
        "width": "8"
      },
      "fan_pct": "32"
    }
  ]
}
```

## Detecting a driver update that needs a restart

A running container keeps the driver libraries it started with, so `nvidia-smi`
can keep working here after the host driver was updated. `/driver` compares the
loaded kernel module with the driver library installed on the host. It needs the
host's library directory, mounted read-only:

```yaml
    volumes:
      - /usr/lib/x86_64-linux-gnu:/host-lib:ro
```

```json
{"ok": true, "loaded": "595.112.07", "installed": "595.112.13", "match": false}
```

Without the mount, `/driver` returns `"ok": false`; all other endpoints work
unchanged. Set `HOST_LIB_DIR` to use a different path inside the container.

## Querying from another container

```bash
# Inside your container (same Docker network):
curl http://nvidia-smi-service:8765/gpus
curl http://nvidia-smi-service:8765/gpu/0
curl http://nvidia-smi-service:8765/health
```

## Permissions

- **Strictly read-only**: no POST, PUT, PATCH, or DELETE endpoints
- No system mutation, no GPU config changes
- `nvidia-smi` is already read-only by design

## CI/CD (GitHub Actions)

Workflows run automatically on every push and pull request to `main`.

- **CI** (`ci.yml`): formatting check (ruff), linting (ruff), unit tests + docs-consistency tests (pytest), coverage report with ≥ 80 % threshold, coverage upload to Codecov, and a Trivy container security scan that fails on any HIGH or CRITICAL CVE with a fix available
- **docker build** (`docker-image.yml`): verifies the Docker image builds cleanly
- **Publish** (`docker-publish.yml`): triggered on version tags — publishes to GitHub Container Registry:
   ```bash
   git tag v1.0.0
   git push origin v1.0.0
   ```
   → Image available at `ghcr.io/sebgru/nvidia-smi-service:latest`

## Testing

```bash
# Unit tests (no GPU or running container required):
pip install pytest pytest-cov
pytest tests/test_unit.py tests/test_docs.py -v --cov=. --cov-report=term-missing

# Integration tests (requires a running container):
python3 tests/test_api.py
```

## Requirements

- Docker with [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- NVIDIA driver (any version, `nvidia-smi` provided by the host)

## License

MIT
