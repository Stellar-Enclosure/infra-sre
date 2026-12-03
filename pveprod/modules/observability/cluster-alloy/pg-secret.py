#!/usr/bin/env python3
"""Build protected PostgreSQL read-only DSNs and stream them to kubectl."""

import base64
import json
import subprocess
from urllib.parse import quote, urlencode

CLUSTERS = (("data-test", "pg-test"), ("data-prod", "pg-app"), ("data-prod", "pg-platform"))
DSN_OPTIONS = urlencode({
    "sslmode": "verify-full",
    "sslrootcert": "/var/run/cnpl/internal/ca.crt",
    "connect_timeout": "3",
    "default_transaction_read_only": "on",
    "statement_timeout": "3000",
})


def dsn(namespace, cluster):
    response = subprocess.run(["kubectl", "-n", namespace, "get", "secret", f"{cluster}-ops-auth", "-o", "json"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=12)
    if response.returncode:
        raise SystemExit(f"Could not read approved PostgreSQL identity for {cluster}")
    values = json.loads(response.stdout)["data"]
    user, password = (quote(base64.b64decode(values[field], validate=True), safe="")
                      for field in ("username", "password"))
    if not user or not password:
        raise SystemExit(f"Invalid PostgreSQL monitoring identity for {cluster}")
    uri = f"postgresql://{user}:{password}@{cluster}-rw.{namespace}.svc.cluster.local:5432/app?{DSN_OPTIONS}"
    return base64.b64encode(uri.encode()).decode()


def main():
    print(json.dumps({
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {"name": "stage12-pg-observation", "namespace": "observability",
                     "labels": {"app.kubernetes.io/part-of": "pveprod-stage12"}},
        "data": {cluster: dsn(namespace, cluster) for namespace, cluster in CLUSTERS},
    }))


if __name__ == "__main__":
    main()
