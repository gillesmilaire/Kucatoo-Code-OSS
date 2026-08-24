"""
Hosting tier catalog — drives the Sites-tab deploy picker (§2) and the
Settings-page owner toggles (§6) of the hosting plan.

A tier is a triple of (image tag, memory, volume choices):

- ``registry.fly.io/kucatoo-code:slim`` (Micro 256 MB / Basic 512 MB) vs
  ``registry.fly.io/kucatoo-code:full`` (Plus 1 GB / Pro 2 GB) — the
  Dockerfile ``BUILD`` arg split, pushed to the fly.io registry; see
  docs/wiki/hosting.md.
- Volumes are fly.io's extend-only disks: the picker offers 1/2/3/5 GB
  per tier (defaults Micro 1 / Basic 2 / Plus 3 / Pro 5).
- Prices are env-driven: a tier whose ``price_env`` is unset is "price
  gated" — shown in the picker but deploy blocked (the plan gates
  Micro/Plus/Pro on STRIPE_PRICE_ID_MICRO / _PLUS / _PRO; Basic rides
  STRIPE_PRICE_ID).

The runtime truth for the ``enabled`` switch lives in the ``tier_config``
table of clients.db — seeded from ``TIER_DEFAULTS`` on first connect and
toggled by the owner in Settings. This module maps defaults + validates;
it never touches the database (callers pass the tier_config rows in).
"""

from __future__ import annotations

import os

#: Registry that hosts the shared tier images. The catalog stores the FULL
#: pullable reference (registry + tag) so both the Machines API (``image=``)
#: and the flyctl fallback (``--image``) resolve it without a local build.
#: Change this single value if the images move (e.g. to Docker Hub).
IMAGE_REGISTRY = "registry.fly.io"

# Pinned tier-image digests (built with --provenance=false --sbom=false).
# fly's Machines API caches the mutable `:slim`/`:full` tag resolution, so a
# fresh push under the same tag does NOT reach newly-provisioned VMs until the
# cache clears. Pin the verified digest so provisioning always runs the current
# code. Bump these whenever the images are rebuilt.
SLIM_IMAGE = (
    f"{IMAGE_REGISTRY}/kucatoo-code:slim"
    "@sha256:848af8ea592001c166957761bcbdc44d3a5d8dbdf086c6808292828ceaffd4ad"
)
FULL_IMAGE = (
    f"{IMAGE_REGISTRY}/kucatoo-code:full"
    "@sha256:50b9f13686effc8cc4ac136f167524ed828549cfa1e907bc6f6704f4240f0137"
)

#: Catalog order for the UI. Pro ships disabled (hidden until defined);
#: escape-hatch sizes (4/8 GB) are NOT tiers — operator-assigned only.
TIER_DEFAULTS = (
    {
        "tier": "micro",
        "label": "Micro",
        "vm_size": "shared-cpu-1x",
        "memory_mb": 256,
        "volume_gb": 1,
        "volumes_gb": (1, 2, 3, 5),
        "image_tag": SLIM_IMAGE,
        "price_env": "STRIPE_PRICE_ID_MICRO",
        "enabled": 1,
        # Shared-key access (subscriber caps): Micro is BYOK-only — no
        # shared models, no operator-key budget.
        "shared_models": (),
        "cap_env": "SUBSCRIBER_CAP_MICRO_USD",
    },
    {
        "tier": "basic",
        "label": "Basic",
        "vm_size": "shared-cpu-1x",
        "memory_mb": 512,
        "volume_gb": 2,
        "volumes_gb": (1, 2, 3, 5),
        "image_tag": SLIM_IMAGE,
        "price_env": "STRIPE_PRICE_ID",
        "enabled": 1,
        "shared_models": ("deepseek-v4-flash",),
        "cap_env": "SUBSCRIBER_CAP_BASIC_USD",
    },
    {
        "tier": "plus",
        "label": "Plus",
        "vm_size": "shared-cpu-1x",
        "memory_mb": 1024,
        "volume_gb": 3,
        "volumes_gb": (1, 2, 3, 5),
        "image_tag": FULL_IMAGE,
        "price_env": "STRIPE_PRICE_ID_PLUS",
        "enabled": 1,
        "shared_models": ("deepseek-v4-flash", "deepseek-v4-pro"),
        "cap_env": "SUBSCRIBER_CAP_PLUS_USD",
    },
    {
        "tier": "pro",
        "label": "Pro",
        "vm_size": "shared-cpu-1x",
        "memory_mb": 2048,
        "volume_gb": 5,
        "volumes_gb": (1, 2, 3, 5),
        "image_tag": FULL_IMAGE,
        "price_env": "STRIPE_PRICE_ID_PRO",
        "enabled": 0,
        "shared_models": ("deepseek-v4-flash", "deepseek-v4-pro"),
        "cap_env": "SUBSCRIBER_CAP_PRO_USD",
    },
)

TIER_NAMES = tuple(spec["tier"] for spec in TIER_DEFAULTS)


def default_by_tier(tier: str) -> dict | None:
    """The code-default spec for a tier name, or None."""
    for spec in TIER_DEFAULTS:
        if spec["tier"] == tier:
            return dict(spec)
    return None


def tier_price_id(tier: str) -> str:
    """The Stripe price id for a tier from its env var ('' when unset)."""
    spec = default_by_tier(tier)
    if spec is None:
        return ""
    return (os.environ.get(spec["price_env"]) or "").strip()


def picker_payload(config_rows: list[dict] | None = None) -> list[dict]:
    """Tier descriptors for the deploy picker and the Settings toggles.

    ``config_rows`` = ``clients.list_tier_config()`` (the DB truth for
    ``enabled``); code defaults fill anything missing. Each entry carries
    everything the UI needs: label, vm shape, volume choices, image tag,
    the price gate and the enabled switch.
    """
    rows = {row["tier"]: row for row in (config_rows or [])}
    out = []
    for spec in TIER_DEFAULTS:
        row = rows.get(spec["tier"], {})
        enabled = bool(row.get("enabled", spec["enabled"]))
        price_id = (row.get("price_id") or tier_price_id(spec["tier"])).strip()
        out.append({
            "tier": spec["tier"],
            "label": spec["label"],
            "vm_size": spec["vm_size"],
            "memory_mb": spec["memory_mb"],
            "volume_gb": spec["volume_gb"],
            "volumes_gb": list(spec["volumes_gb"]),
            "image_tag": spec["image_tag"],
            "price_id": price_id,
            "price_gated": not price_id,
            "enabled": enabled,
        })
    return out


def resolve_tier(
    tier: str,
    volume_gb: int | str | None,
    config_rows: list[dict] | None = None,
    require_price: bool = True,
) -> tuple[dict | None, str | None]:
    """Validate a (tier, volume) selection → fly parameters, or an error.

    Returns ``(params, None)`` on success; ``(None, message)`` otherwise.
    Checks, in order: known tier, enabled (tier_config), volume in the
    offered list, and a configured price (env or the stored row) — the
    price check is skipped with ``require_price=False`` (the pay-hub hook
    uses that: the hub already verified the entitlement).
    """
    tier = (tier or "").strip().lower()
    spec = default_by_tier(tier)
    if spec is None:
        return None, (
            f"unknown tier '{tier}' (choose from {', '.join(TIER_NAMES)}).")
    rows = {row["tier"]: row for row in (config_rows or [])}
    row = rows.get(tier, {})
    if not bool(row.get("enabled", spec["enabled"])):
        return None, (
            f"tier '{tier}' is not offered right now (toggled off by the operator).")
    try:
        volume_gb = int(volume_gb)
    except (TypeError, ValueError):
        return None, "volume_gb must be an integer (GB)."
    if volume_gb not in spec["volumes_gb"]:
        return None, (
            f"volume {volume_gb} GB is not offered for tier '{tier}';"
            f" choose from {list(spec['volumes_gb'])} GB.")
    price_id = (row.get("price_id") or tier_price_id(tier)).strip()
    if require_price and not price_id:
        return None, (
            f"tier '{tier}' has no price configured yet — deploy is gated"
            f" until {spec['price_env']} is set.")
    return {
        "tier": tier,
        "vm_size": spec["vm_size"],
        "memory_mb": spec["memory_mb"],
        "volume_gb": volume_gb,
        "image_tag": spec["image_tag"],
        "price_id": price_id,
    }, None
