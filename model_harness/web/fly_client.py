"""Fly.io Machines REST API client — the ported provisioner (hosting plan §8).

Ported 2026-08-15 from the retired Kucatoo-App-Deploy-Tool's
``deploytool/fly.py`` (pure REST, no flyctl) and extended for the tier
lifecycle:

- machines: create/list/get/start/stop/delete/wait, ``set_machine_memory``
  (``fly machines update --vm-memory`` equivalent — plan §3),
- volumes: create/list/delete, ``extend_volume`` (``fly volumes extend`` —
  plan §3; fly volumes cannot shrink),
- apps: create/get/delete, ``list_apps`` (GraphQL), ``suspend_app`` /
  ``resume_app`` (the §4 soft-delete window),
- shared IPv4 + managed TLS certs via GraphQL (the Machines REST API has
  no IP/cert endpoints).

Auth is the operator's ``FLY_API_TOKEN`` env var (never a CLI login);
``routes_fly.py`` uses this client when the token is set and keeps the
legacy flyctl subprocess path as a local-dev fallback. API docs:
https://fly.io/docs/machines/api/
"""

from __future__ import annotations

import logging

import requests

logger = logging.getLogger(__name__)

#: The fly.io regions customers/operator may place an instance in. Code →
#: human label. Source: https://fly.io/docs/reference/regions/
FLY_REGIONS: dict[str, str] = {
    "ams": "Amsterdam, Netherlands",
    "arn": "Stockholm, Sweden",
    "bom": "Mumbai, India",
    "cdg": "Paris, France",
    "dfw": "Dallas, Texas (US)",
    "ewr": "Secaucus, NJ (US)",
    "fra": "Frankfurt, Germany",
    "gru": "Sao Paulo, Brazil",
    "iad": "Ashburn, Virginia (US)",
    "jnb": "Johannesburg, South Africa",
    "lax": "Los Angeles, California (US)",
    "lhr": "London, United Kingdom",
    "nrt": "Tokyo, Japan",
    "ord": "Chicago, Illinois (US)",
    "sin": "Singapore, Singapore",
    "sjc": "San Jose, California (US)",
    "syd": "Sydney, Australia",
    "yyz": "Toronto, Canada",
}


class FlyAPIError(RuntimeError):
    """Raised for non-2xx API/GraphQL responses (carries status + body)."""

    def __init__(self, message: str, status: int | None = None,
                 body: str | None = None):
        super().__init__(message)
        self.status = status
        self.body = body


class FlyClient:
    API_BASE = "https://api.machines.dev/v1"
    GRAPHQL = "https://api.fly.io/graphql"

    def __init__(self, token: str, org: str = "personal", timeout: int = 30):
        self.token = token
        self.org = org
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        })

    # ------------------------------------------------------------------
    # low level
    # ------------------------------------------------------------------
    def _request(self, method: str, path: str, json_body=None, params=None):
        url = path if path.startswith("http") else f"{self.API_BASE}{path}"
        resp = self.session.request(
            method, url, json=json_body, params=params, timeout=self.timeout)
        if resp.status_code >= 400:
            raise FlyAPIError(
                f"Fly API {method} {path} -> HTTP {resp.status_code}",
                status=resp.status_code, body=resp.text[:500])
        if resp.status_code == 204 or not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError:
            return {"raw": resp.text}

    def _graphql(self, query: str, variables: dict | None = None):
        resp = self.session.post(
            self.GRAPHQL,
            json={"query": query, "variables": variables or {}},
            timeout=self.timeout)
        if resp.status_code >= 400:
            raise FlyAPIError(
                f"Fly GraphQL -> HTTP {resp.status_code}",
                status=resp.status_code, body=resp.text[:500])
        payload = resp.json()
        if payload.get("errors"):
            raise FlyAPIError(f"Fly GraphQL errors: {payload['errors']}")
        return payload.get("data", {})

    # ------------------------------------------------------------------
    # apps
    # ------------------------------------------------------------------
    def _org_id(self) -> str:
        """The numeric organization id for ``self.org`` (its slug).

        ``createApp`` (GraphQL) wants the id, not the slug. Cached per client.
        """
        if getattr(self, "_org_id_cache", None):
            return self._org_id_cache
        query = """
        query($slug: String!) {
          organization(slug: $slug) { id }
        }"""
        data = self._graphql(query, {"slug": self.org})
        self._org_id_cache = data.get("organization", {}).get("id") or self.org
        return self._org_id_cache

    def create_app(self, app_name: str, region: str = "fra") -> dict:
        """Create the app via GraphQL so the ``<app>.fly.dev`` subdomain and
        DNS record are enabled. The REST ``POST /apps`` creates a bare app
        WITHOUT the subdomain, which leaves it unreachable (no release / no
        DNS). ``enableSubdomains`` is the flag ``flyctl apps create`` sets.
        """
        query = """
        mutation($input: CreateAppInput!) {
          createApp(input: $input) { app { id name } }
        }"""
        variables = {
            "input": {
                "organizationId": self._org_id(),
                "name": app_name,
                "machines": True,
                "enableSubdomains": True,
                "preferredRegion": region,
            }
        }
        data = self._graphql(query, variables)
        return data.get("createApp", {}).get("app", {})

    def get_app(self, app_name: str) -> dict | None:
        try:
            return self._request("GET", f"/apps/{app_name}")
        except FlyAPIError as exc:
            if exc.status == 404:
                return None
            raise

    def delete_app(self, app_name: str) -> dict:
        return self._request("DELETE", f"/apps/{app_name}")

    def suspend_app(self, app_name: str) -> dict:
        """Suspend all machines (the §4 soft-delete window; cheap — only
        the volume keeps billing)."""
        return self._request("POST", f"/apps/{app_name}/suspend")

    def resume_app(self, app_name: str) -> dict:
        return self._request("POST", f"/apps/{app_name}/resume")

    def list_apps(self) -> list[dict]:
        """App list via GraphQL, shaped like the old ``flyctl apps list``
        parse: name/status/latest_deploy/created_at. Fail-open to []."""
        query = """
        query($org: ID, $first: Int) {
          apps(type: "container", first: $first, organizationId: $org) {
            nodes {
              name
              status
              currentRelease { createdAt }
            }
          }
        }"""
        try:
            data = self._graphql(query, {"org": self._org_id(), "first": 200})
        except FlyAPIError as exc:
            logger.warning("fly list_apps failed: %s", exc)
            return []
        apps = []
        for node in ((data.get("apps") or {}).get("nodes") or []):
            if not isinstance(node, dict):
                continue
            release = node.get("currentRelease") or {}
            apps.append({
                "name": node.get("name") or "",
                "status": node.get("status") or "",
                "latest_deploy": release.get("createdAt") or None,
                "created_at": None,  # not exposed
            })
        return apps

    # ------------------------------------------------------------------
    # volumes
    # ------------------------------------------------------------------
    def create_volume(self, app_name: str, region: str, size_gb: int,
                      name: str = "data") -> dict:
        return self._request(
            "POST",
            f"/apps/{app_name}/volumes",
            {"name": name, "region": region, "size_gb": size_gb})

    def list_volumes(self, app_name: str) -> list:
        return self._request("GET", f"/apps/{app_name}/volumes")

    def delete_volume(self, app_name: str, volume_id: str) -> dict:
        return self._request("DELETE", f"/apps/{app_name}/volumes/{volume_id}")

    def extend_volume(self, app_name: str, volume_id: str, size_gb: int) -> dict:
        """Grow a volume (``fly volumes extend``); fly volumes NEVER shrink."""
        return self._request(
            "PUT", f"/apps/{app_name}/volumes/{volume_id}",
            {"size_gb": size_gb})

    # ------------------------------------------------------------------
    # machines
    # ------------------------------------------------------------------
    def create_machine(self, app_name: str, config: dict,
                       region: str | None = None, name: str | None = None) -> dict:
        body: dict = {"config": config}
        if region:
            body["region"] = region
        if name:
            body["name"] = name
        return self._request("POST", f"/apps/{app_name}/machines", body)

    def list_machines(self, app_name: str) -> list:
        return self._request("GET", f"/apps/{app_name}/machines")

    def get_machine(self, app_name: str, machine_id: str) -> dict:
        return self._request("GET", f"/apps/{app_name}/machines/{machine_id}")

    def start_machine(self, app_name: str, machine_id: str) -> dict:
        return self._request(
            "POST", f"/apps/{app_name}/machines/{machine_id}/start")

    def stop_machine(self, app_name: str, machine_id: str) -> dict:
        return self._request(
            "POST", f"/apps/{app_name}/machines/{machine_id}/stop")

    def delete_machine(self, app_name: str, machine_id: str,
                       force: bool = True) -> dict:
        return self._request(
            "DELETE",
            f"/apps/{app_name}/machines/{machine_id}",
            params={"force": "true" if force else "false"})

    def update_machine(self, app_name: str, machine_id: str,
                       config: dict) -> dict:
        """Partial machine update (the API merges the config fields)."""
        return self._request(
            "POST", f"/apps/{app_name}/machines/{machine_id}",
            {"config": config})

    def set_machine_memory(self, app_name: str, machine_id: str,
                           memory_mb: int, cpus: int = 1) -> dict:
        """``fly machines update --vm-memory`` equivalent (plan §3)."""
        return self.update_machine(app_name, machine_id, {
            "guest": {"cpu_kind": "shared", "cpus": cpus,
                      "memory_mb": memory_mb}})

    def wait_for_state(self, app_name: str, machine_id: str,
                       state: str = "started", timeout: int = 60,
                       instance_id: str | None = None) -> dict:
        params: dict = {"state": state, "timeout": timeout}
        if instance_id:
            params["instance_id"] = instance_id
        return self._request(
            "GET", f"/apps/{app_name}/machines/{machine_id}/wait",
            params=params)

    # ------------------------------------------------------------------
    # IP addresses & certificates (GraphQL — not in the Machines REST API)
    # ------------------------------------------------------------------
    def allocate_shared_ipv4(self, app_name: str) -> dict:
        """Allocate a *shared* IPv4 — free, unlike a dedicated IPv4 (~$2/mo)."""
        query = """
        mutation($appId: ID!) {
          allocateIpAddress(input: {appId: $appId, type: shared_v4}) {
            ipAddress { id address type region }
          }
        }"""
        data = self._graphql(query, {"appId": app_name})
        return data.get("allocateIpAddress", {}).get("ipAddress", {})

    def create_release(self, app_name: str, image: str, memory_mb: int,
                       region: str) -> dict:
        """Create a *release* so the fly proxy registers the machine's
        services and the ``<app>.fly.dev`` DNS record resolves.

        The raw Machines REST ``create_machine`` provisions the machine but
        does NOT create a release — without one the app shows "hasn't been
        released yet" and is unreachable (the fly proxy routes traffic by
        release). ``flyctl deploy`` does this under the hood; here we call
        the GraphQL ``createRelease`` mutation directly (GraphQL enums are
        UPPERCASE, and ``platformVersion`` must be ``"machines"``).
        """
        query = """
        mutation($input: CreateReleaseInput!) {
          createRelease(input: $input) {
            release { id version status }
          }
        }"""
        definition = {
            "app": app_name,
            "primary_region": region,
            "services": [
                {
                    "protocol": "tcp",
                    "internal_port": 8080,
                    "ports": [
                        {"port": 80, "handlers": ["http"]},
                        {"port": 443, "handlers": ["tls", "http"]},
                    ],
                }
            ],
            "vm": [{"size": "shared-cpu-1x", "memory_mb": memory_mb}],
            "mounts": [{"source": "data", "destination": "/data"}],
        }
        variables = {
            "input": {
                "appId": app_name,
                "image": image,
                "platformVersion": "machines",
                "definition": definition,
                "strategy": "IMMEDIATE",
            }
        }
        data = self._graphql(query, variables)
        return data.get("createRelease", {}).get("release", {})

    def add_certificate(self, app_name: str, hostname: str) -> dict:
        """Request a managed TLS certificate for ``hostname`` via the REST
        Machines API (``POST /apps/{app}/certificates/acme``).

        Returns the full response, including ``dns_requirements`` — the exact
        DNS records (CNAME/A, ACME challenge, ownership TXT) the caller must
        create for fly to validate ownership and issue the cert. Fail-open:
        ``{}`` on any error.
        """
        try:
            return self._request(
                "POST", f"/apps/{app_name}/certificates/acme",
                {"hostname": hostname})
        except FlyAPIError:
            return {}

    def get_certificate(self, app_name: str, hostname: str) -> dict:
        """The managed cert for ``hostname`` (``{}`` when none yet).

        Returns the raw GraphQL node (``{hostname, configured, ...}``) so the
        caller can read issuance state; ``configured=True`` means issued/active.
        """
        query = """
        query($appId: String!) {
          app(id: $appId) {
            certificates {
              nodes { hostname configured clientStatus }
            }
          }
        }"""
        try:
            data = self._graphql(query, {"appId": app_name})
        except FlyAPIError:
            return {}
        nodes = ((data.get("app") or {}).get("certificates") or {}).get("nodes") or []
        for node in nodes:
            if isinstance(node, dict) and node.get("hostname") == hostname:
                return node
        return {}

    def delete_certificate(self, app_name: str, hostname: str) -> dict:
        """Remove the managed certificate for ``hostname``."""
        query = """
        mutation($appId: ID!, $hostname: String!) {
          deleteCertificate(appId: $appId, hostname: $hostname) {
            app { id }
          }
        }"""
        return self._graphql(query, {"appId": app_name, "hostname": hostname})

    # ------------------------------------------------------------------
    # machine config builder
    # ------------------------------------------------------------------
    @staticmethod
    def build_machine_config(
        image: str,
        volume_id: str,
        env: dict | None = None,
        memory_mb: int = 256,
        cpus: int = 1,
        internal_port: int = 8080,
        mount_path: str = "/data",
        auto_stop: bool = True,
        auto_start: bool = True,
    ) -> dict:
        """Lowest-cost machine config: shared-cpu-1x, autostop/autostart,
        ``min_machines_running=0`` — an idle client consumes zero compute
        and wakes on the next HTTP request (~300ms–1s cold start)."""
        return {
            "image": image,
            "env": env or {},
            "guest": {"cpu_kind": "shared", "cpus": cpus, "memory_mb": memory_mb},
            "mounts": [{"volume": volume_id, "path": mount_path}],
            "restart": {"policy": "always"},
            "services": [
                {
                    "protocol": "tcp",
                    "internal_port": internal_port,
                    "autostop": auto_stop,
                    "autostart": auto_start,
                    "min_machines_running": 0,
                    "ports": [
                        {"port": 80, "handlers": ["http"]},
                        {"port": 443, "handlers": ["tls", "http"]},
                    ],
                }
            ],
        }
