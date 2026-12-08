"""Plan creates against current state and apply them in dependency order."""

from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote, urlsplit

import requests

from .model import KINDS, ProvisioningError, Resource, fields


class Client(Protocol):
    def get(self, resource: Resource) -> dict | None: ...

    def create(self, resource: Resource) -> bool: ...


class MemoryClient:
    def __init__(self):
        self.resources = {}

    def get(self, resource):
        return self.resources.get(resource.key)

    def create(self, resource):
        if resource.key in self.resources:
            return False
        self.resources[resource.key] = resource.payload
        return True


class _BearerAuth(requests.auth.AuthBase):
    def __init__(self, token):
        self.token = token

    def __call__(self, request):
        request.headers["Authorization"] = f"Bearer {self.token}"
        return request


class RestClient:
    """Assumed adapter contract, not a verified Dell AIDP 1.7 API."""

    def __init__(self, base_url, token, routes):
        try:
            url = urlsplit(base_url)
        except ValueError:
            raise ProvisioningError("AIDP_URL must be a valid HTTPS base URL") from None
        if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
            raise ProvisioningError("AIDP_URL must be an HTTPS base URL without credentials, query or fragment")
        if not token or any(char.isspace() for char in token):
            raise ProvisioningError("AIDP_TOKEN must be a nonempty bearer token")
        fields(routes, "routes", *KINDS)
        for kind, route in routes.items():
            fields(route, f"routes.{kind}", "get", "create")
            for method, path in route.items():
                if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
                    raise ProvisioningError(f"routes.{kind}.{method} must be a relative URL path starting with /")
                if method == "get" and "{id}" not in path:
                    raise ProvisioningError(f"routes.{kind}.get must contain {{id}}")
                raw_path = path.replace("{id}", "").replace("{environment}", "")
                if (any(char not in "/-._~" and not (char.isascii() and char.isalnum()) for char in raw_path)
                        or any(part in (".", "..") for part in raw_path.split("/"))):
                    raise ProvisioningError(f"routes.{kind}.{method} has an invalid URL path or placeholder")

        self.base_url = base_url.rstrip("/")
        self.routes = routes
        self.session = requests.Session()
        self.session.auth = _BearerAuth(token)
        self.session.headers["Accept"] = "application/json"

    def _request(self, method, operation, resource, **kwargs):
        path = self.routes[resource.kind][operation].format(
            id=quote(resource.id, safe=""), environment=resource.attributes["environment"],
        )
        try:
            return self.session.request(method, self.base_url + path, timeout=30, allow_redirects=False, **kwargs)
        except requests.RequestException:
            raise ProvisioningError(f"{method} {resource.kind} {resource.id}: request failed") from None

    def get(self, resource):
        response = self._request("GET", "get", resource)
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise ProvisioningError(f"GET {resource.kind} {resource.id}: HTTP {response.status_code}")
        try:
            value = response.json()
        except ValueError:
            value = None
        if not isinstance(value, dict):
            raise ProvisioningError(f"GET {resource.kind} {resource.id}: expected a JSON object")
        return value

    def create(self, resource):
        response = self._request("POST", "create", resource, json=resource.payload)
        if response.status_code == 409:
            return False
        if response.status_code not in (200, 201, 204):
            raise ProvisioningError(f"POST {resource.kind} {resource.id}: HTTP {response.status_code}")
        return True


@dataclass(frozen=True)
class Change:
    resource: Resource
    action: str
    differing_fields: tuple[str, ...] = ()


def plan(resources: list[Resource], client: Client) -> list[Change]:
    changes = []
    for resource in resources:
        current = client.get(resource)
        if current is None:
            changes.append(Change(resource, "create"))
            continue
        differences = tuple(
            key for key, value in resource.payload.items()
            if type(current.get(key)) is not type(value) or current[key] != value
        )
        changes.append(Change(resource, "conflict" if differences else "unchanged", differences))
    return changes


def apply(changes: list[Change], client: Client) -> int:
    if any(change.action == "conflict" for change in changes):
        raise ProvisioningError("Resolve conflicts before applying; no changes were made")
    created = 0
    for change in changes:
        if change.action == "create":
            if client.create(change.resource):
                created += 1
            elif plan([change.resource], client)[0].action != "unchanged":
                resource = change.resource
                raise ProvisioningError(f"Concurrent create did not match for {resource.kind} {resource.id}")
    return created
