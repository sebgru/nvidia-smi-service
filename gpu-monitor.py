#!/usr/bin/env python3
"""Read-only GPU monitoring HTTP server.
Exposes nvidia-smi data as JSON. No write/mutation endpoints.

Usage: python3 server.py [--port 8765]
"""

import http.server
import json
import os
import re
import subprocess
import sys
import urllib.parse

PORT = int(os.environ.get("GPU_MONITOR_PORT", "8765"))

# Version of the kernel module that is loaded right now.
LOADED_DRIVER_FILE = "/sys/module/nvidia/version"
# The host's library directory, mounted read-only. The NVIDIA runtime injects the
# driver libraries when a container starts, so a running container cannot see a
# later host update. Mounting the directory (not one file) keeps the view current.
HOST_LIB_DIR = os.environ.get("HOST_LIB_DIR", "/host-lib")

# Allowlist of valid nvidia-smi --query-gpu field names.
# The /query endpoint validates user input against this set so that
# arbitrary strings are never forwarded to the subprocess argument.
_ALLOWED_QUERY_FIELDS = frozenset(
    (
        # identity
        "index",
        "name",
        "uuid",
        "serial",
        # PCI
        "pci.bus_id",
        "pci.bus",
        "pci.device",
        "pci.device_id",
        "pci.sub_device_id",
        "pci.domain",
        # firmware
        "driver_version",
        "vbios_version",
        # memory
        "memory.total",
        "memory.free",
        "memory.used",
        # utilization
        "utilization.gpu",
        "utilization.memory",
        "utilization.encoder",
        "utilization.decoder",
        # thermals / power
        "temperature.gpu",
        "temperature.memory",
        "power.draw",
        "power.limit",
        "power.default_limit",
        "power.min_limit",
        "power.max_limit",
        "power.management",
        "power.state",
        # clocks
        "clocks.gr",
        "clocks.sm",
        "clocks.mem",
        "clocks.video",
        "clocks.max.gr",
        "clocks.max.sm",
        "clocks.max.mem",
        # PCIe
        "pcie.link.gen.current",
        "pcie.link.gen.max",
        "pcie.link.width.current",
        "pcie.link.width.max",
        # misc
        "fan.speed",
        "timestamp",
        "accounting.mode",
        "display_mode",
        "display_active",
        "persistence_mode",
        "ecc.mode.current",
        "ecc.mode.pending",
    )
)


def _int_or_0(v: str) -> int:
    try:
        return int(v)
    except (ValueError, TypeError):
        return 0


def _float_or_0(v: str) -> float:
    try:
        return float(v)
    except (ValueError, TypeError):
        return 0.0


def driver_status(loaded_file: str, host_lib_dir: str) -> dict:
    """Compare the loaded kernel module with the driver library installed on the host."""
    try:
        with open(loaded_file) as f:
            loaded = f.read().strip()
    except OSError:
        return {"ok": False, "error": "loaded driver version not readable"}
    try:
        target = os.readlink(os.path.join(host_lib_dir, "libnvidia-ml.so.1"))
    except OSError:
        target = ""
    found = re.search(r"\.so\.(\d+(?:\.\d+)+)$", target)
    if not found:
        return {
            "ok": False,
            "loaded": loaded,
            "error": "installed driver version not readable; is HOST_LIB_DIR mounted?",
        }
    installed = found.group(1)
    return {
        "ok": True,
        "loaded": loaded,
        "installed": installed,
        "match": loaded == installed,
    }


def run_nvidia_smi(*args):  # pragma: no cover
    """Run nvidia-smi with given args, return parsed output."""
    cmd = ["nvidia-smi"] + list(args)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if result.returncode != 0:
            return {"error": result.stderr.strip()}
        return {"ok": True, "output": result.stdout.strip()}
    except subprocess.TimeoutExpired:
        return {"error": "nvidia-smi timed out"}
    except FileNotFoundError:
        return {"error": "nvidia-smi not found — is NVIDIA container runtime enabled?"}
    except Exception as e:
        return {"error": str(e)}


def parse_gpu_csv(output: str) -> list:
    """Parse nvidia-smi CSV into list of GPU dicts."""
    gpus = []
    for line in output.strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 11:
            continue
        gpus.append(
            {
                "index": _int_or_0(parts[0]),
                "name": parts[1],
                "pci_bus_id": parts[2],
                "memory_mb": {
                    "used": _int_or_0(parts[3]),
                    "total": _int_or_0(parts[4]),
                    "free": _int_or_0(parts[4]) - _int_or_0(parts[3]),
                },
                "utilization_pct": {
                    "gpu": _int_or_0(parts[5]),
                    "memory": _int_or_0(parts[6]),
                },
                "temperature_c": _int_or_0(parts[7]),
                "power_w": _float_or_0(parts[8]),
                "pcie": {
                    "gen": parts[9],
                    "width": parts[10],
                },
                "fan_pct": parts[11] if len(parts) > 11 else "N/A",
            }
        )
    return gpus


def parse_process_csv(output: str) -> list:
    """Parse nvidia-smi compute apps CSV."""
    procs = []
    for line in output.strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        procs.append(
            {
                "pid": parts[0],
                "process_name": parts[1],
                "gpu_bus_id": parts[2],
                "used_memory_mb": parts[3],
            }
        )
    return procs


GPU_FIELDS = (
    "index,name,pci.bus_id,memory.used,memory.total,"
    "utilization.gpu,utilization.memory,temperature.gpu,"
    "power.draw,pcie.link.gen.current,pcie.link.width.current,"
    "fan.speed"
)


class GPUHandler(http.server.BaseHTTPRequestHandler):  # pragma: no cover
    def _json(self, data, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data, indent=2).encode() + b"\n")

    def _error(self, status, msg):
        self._json({"ok": False, "error": msg}, status)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")

        # Health
        if path in ("", "/", "/health"):
            root = run_nvidia_smi("--version")
            if "error" in root:
                return self._json(
                    {
                        "ok": True,
                        "service": "gpu-monitor",
                        "nvidia_smi": False,
                        "error": root["error"],
                    }
                )
            return self._json(
                {
                    "ok": True,
                    "service": "gpu-monitor",
                    "nvidia_smi": True,
                    "driver_version": root.get("output", "").strip(),
                    "endpoints": {
                        "GET /": "this help",
                        "GET /health": "health check",
                        "GET /version": "nvidia driver + CUDA version",
                        "GET /driver": "loaded vs. installed driver version",
                        "GET /gpus": "all GPU stats as JSON array",
                        "GET /gpu/{index}": "single GPU",
                        "GET /processes": "running GPU processes",
                        "GET /query?fields=...": "custom nvidia-smi query fields",
                    },
                }
            )

        # Version
        if path == "/version":
            data = run_nvidia_smi("--version")
            return self._json(data)

        # Loaded vs. installed driver
        if path == "/driver":
            return self._json(driver_status(LOADED_DRIVER_FILE, HOST_LIB_DIR))

        # All GPUs
        if path == "/gpus":
            data = run_nvidia_smi(f"--query-gpu={GPU_FIELDS}", "--format=csv,noheader,nounits")
            if "error" in data:
                return self._json(data)
            return self._json({"ok": True, "gpus": parse_gpu_csv(data["output"])})

        # Single GPU
        if path.startswith("/gpu/"):
            idx = path.split("/")[-1]
            data = run_nvidia_smi(
                f"--id={idx}",
                f"--query-gpu={GPU_FIELDS}",
                "--format=csv,noheader,nounits",
            )
            if "error" in data:
                return self._json(data)
            gpus = parse_gpu_csv(data["output"])
            if gpus:
                return self._json({"ok": True, "gpu": gpus[0]})
            return self._json({"ok": False, "error": f"GPU {idx} not found"}, 404)

        # Processes
        if path == "/processes":
            data = run_nvidia_smi(
                "--query-compute-apps=pid,process_name,gpu_bus_id,used_memory",
                "--format=csv,noheader,nounits",
            )
            if "error" in data:
                return self._json(data)
            return self._json({"ok": True, "processes": parse_process_csv(data["output"])})

        # Custom query — fields validated against known nvidia-smi allowlist
        if path == "/query":
            params = urllib.parse.parse_qs(parsed.query)
            fields = params.get("fields", [GPU_FIELDS])[0]
            requested = [f.strip() for f in fields.split(",")]
            invalid = [f for f in requested if f not in _ALLOWED_QUERY_FIELDS]
            if invalid:
                return self._error(400, f"Unknown query fields: {', '.join(invalid)}")
            data = run_nvidia_smi(f"--query-gpu={fields}", "--format=csv,noheader,nounits")
            if "error" in data:
                return self._json(data)
            return self._json({"ok": True, "fields": fields, "data": data["output"]})

        self._error(404, f"Unknown endpoint: {path}")

    def do_POST(self):
        self._error(405, "POST not allowed — read-only service")

    def log_message(self, fmt, *args):
        pass  # Stay quiet


if __name__ == "__main__":  # pragma: no cover
    if "--port" in sys.argv:
        PORT = int(sys.argv[sys.argv.index("--port") + 1])
    server = http.server.HTTPServer(("0.0.0.0", PORT), GPUHandler)
    print(f"✅ GPU Monitor running on port {PORT}")
    server.serve_forever()
