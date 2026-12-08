"""Compile and validate one domain specification."""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

ENVIRONMENTS = ("stage", "prod")
LAYERS = ("raw", "curated", "consumption")
CLASSIFICATIONS = ("Public", "Internal", "Confidential", "Restricted")
KINDS = ("domain", "product", "catalog", "schema", "object_store", "resource_pool", "role", "grant", "spark_job")
PERMISSIONS = {
    "product": {"read", "write"},
    "catalog": {"read", "write"},
    "object_store": {"read", "write"},
    "resource_pool": {"use"},
}


class ProvisioningError(ValueError):
    pass


_BOOL_TAG = "tag:yaml.org,2002:bool"


class _UniqueLoader(yaml.SafeLoader):
    yaml_implicit_resolvers = {
        first: [(tag, pattern) for tag, pattern in resolvers if tag != _BOOL_TAG]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def construct_mapping(self, node, deep=False):
        self.flatten_mapping(node)
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ProvisioningError("YAML mapping keys must be unique strings")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


_UniqueLoader.add_implicit_resolver(
    _BOOL_TAG, re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), "tTfF",
)


def read_yaml(path: Path):
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueLoader)
    except (OSError, UnicodeError, yaml.YAMLError):
        raise ProvisioningError(f"Cannot read YAML: {path}") from None


def fields(value, label, *keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ProvisioningError(f"{label} must contain exactly: {', '.join(keys)}")
    return value


def named(value, label, *keys):
    if not isinstance(value, dict) or not value:
        raise ProvisioningError(f"{label} must be a nonempty mapping")
    for name, item in value.items():
        if not re.fullmatch("[a-z][a-z0-9]{0,19}", name):
            raise ProvisioningError(f"{label} names must be 1–20 lowercase letters/digits, starting with a letter")
        yield name, fields(item, f"{label}.{name}", *keys)


def nonempty(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ProvisioningError(f"{label} must be a nonempty string")
    return value


def positive(value, label):
    if type(value) is not int or value <= 0:
        raise ProvisioningError(f"{label} must be a positive integer")
    return value


def boolean(value, label):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        word = value.casefold()
        if word in ("yes", "on"):
            return True
        if word in ("no", "off"):
            return False
    raise ProvisioningError(f"{label} must be boolean")


def reference(value, choices, label):
    if not isinstance(value, str) or value not in choices:
        raise ProvisioningError(f"{label} references an unknown or unsupported value")
    return value


@dataclass(frozen=True)
class Resource:
    kind: str
    id: str
    attributes: dict

    @property
    def key(self):
        return self.kind, self.id

    @property
    def payload(self):
        return {"id": self.id, **self.attributes}


def load_domain(path: Path, env):
    return compile_domain(read_yaml(path), env, expected_domain=path.stem)


def compile_domain(spec, env, *, expected_domain=None):
    reference(env, ENVIRONMENTS, "environment")
    fields(spec, "spec", "domain", "environments", "products", "object_stores", "resource_pools", "roles", "spark_jobs")
    domain, metadata = next(iter(named(spec["domain"], "domain", "name", "owner", "steward", "team")))
    if len(spec["domain"]) != 1:
        raise ProvisioningError("A spec must declare exactly one domain")
    if expected_domain is not None and domain != expected_domain:
        raise ProvisioningError(f"Domain key {domain!r} must match the spec filename stem {expected_domain!r}")
    for key, value in metadata.items():
        nonempty(value, f"domain.{key}")
    fields(spec["environments"], "environments", *ENVIRONMENTS)
    for label, config in spec["environments"].items():
        fields(config, f"environments.{label}", "pool_quotas")
        if not isinstance(spec["resource_pools"], dict):
            raise ProvisioningError("resource_pools must be a mapping")
        fields(config["pool_quotas"], f"environments.{label}.pool_quotas", *spec["resource_pools"])
        for pool, quota in config["pool_quotas"].items():
            fields(quota, f"{label}.{pool} quota", "max_cores", "max_memory_gib")
            for key, value in quota.items():
                positive(value, f"{label}.{pool}.{key}")
    quotas = spec["environments"][env]["pool_quotas"]

    resources = {kind: [] for kind in KINDS}
    domain_id = f"{env}-{domain}"

    def add(kind, id_, **attributes):
        resource = Resource(kind, id_, {"environment": env, "domain_id": domain_id, **attributes})
        resources[kind].append(resource)
        return id_

    add("domain", domain_id, name=metadata["name"], owner=metadata["owner"], steward=metadata["steward"], team=metadata["team"])
    targets = {kind: {} for kind in PERMISSIONS}
    for product, item in named(spec["products"], "products", "name", "classification", "catalogs"):
        product_key = f"{domain}.{product}"
        product_id = add("product", f"{env}-{product_key}", product_key=product_key,
                         name=nonempty(item["name"], "product.name"),
                         classification=reference(item["classification"], CLASSIFICATIONS, "product.classification"))
        targets["product"][product] = product_id
        for catalog, catalog_spec in named(item["catalogs"], "catalogs", "layers"):
            catalog_name = f"{env}_{domain}_{product}_{catalog}"
            catalog_id = add("catalog", catalog_name, product_id=product_id, name=catalog_name)
            targets["catalog"][f"{product}.{catalog}"] = catalog_id
            layers = catalog_spec["layers"]
            if not isinstance(layers, list) or not layers:
                raise ProvisioningError("catalog.layers must be a nonempty list")
            seen = set()
            for layer in layers:
                reference(layer, LAYERS, "catalog.layers")
                if layer in seen:
                    raise ProvisioningError("catalog.layers must not contain duplicates")
                seen.add(layer)
                schema = f"{env}_{domain}_{layer}"
                add("schema", f"{catalog_id}.{schema}", catalog_id=catalog_id, name=schema)

    for store, item in named(spec["object_stores"], "object_stores", "versioning"):
        versioning = boolean(item["versioning"], "object_store.versioning")
        bucket = f"aidp-{env}-{domain}-{store}"
        targets["object_store"][store] = add("object_store", bucket, bucket=bucket, versioning=versioning)

    for pool, item in named(spec["resource_pools"], "resource_pools", "name"):
        targets["resource_pool"][pool] = add("resource_pool", f"{domain_id}-{pool}",
                                             name=nonempty(item["name"], "resource_pool.name"), **quotas[pool])

    roles = {}
    role_grants = {}
    for role, item in named(spec["roles"], "roles", "permissions"):
        group = f"aidp-{env}-{domain}-{role}"
        role_id = roles[role] = add("role", group, group=group)
        role_grants[role] = set()
        if not isinstance(item["permissions"], list) or not item["permissions"]:
            raise ProvisioningError("role.permissions must be a nonempty list")
        for grant in item["permissions"]:
            fields(grant, "permission", "kind", "target", "action")
            kind = reference(grant["kind"], PERMISSIONS, "permission.kind")
            target = reference(grant["target"], targets[kind], "permission.target")
            action = reference(grant["action"], PERMISSIONS[kind], "permission.action")
            if (kind, target, action) in role_grants[role]:
                raise ProvisioningError("role permissions must not contain duplicate grants")
            role_grants[role].add((kind, target, action))
            add("grant", f"{role_id}:{kind}:{target}:{action}", role_id=role_id,
                target_kind=kind, target_id=targets[kind][target], action=action)

    for job, item in named(spec["spark_jobs"], "spark_jobs", "object_store", "pool", "role", "application_key"):
        store = reference(item["object_store"], targets["object_store"], "spark_job.object_store")
        pool = reference(item["pool"], targets["resource_pool"], "spark_job.pool")
        role = reference(item["role"], roles, "spark_job.role")
        if not {("object_store", store, "read"), ("resource_pool", pool, "use")} <= role_grants[role]:
            raise ProvisioningError("Spark job role needs read on its object store and use on its resource pool")
        key = nonempty(item["application_key"], "spark_job.application_key")
        if any(not re.fullmatch(r"[A-Za-z0-9._-]+", segment) or segment in (".", "..") for segment in key.split("/")):
            raise ProvisioningError("spark_job.application_key must be a relative object key")
        bucket = targets["object_store"][store]
        add("spark_job", f"{domain_id}-{job}", object_store_id=bucket, resource_pool_id=targets["resource_pool"][pool],
            role_id=roles[role], application=f"s3://{bucket}/{key}")

    return [resource for kind in KINDS for resource in resources[kind]]
