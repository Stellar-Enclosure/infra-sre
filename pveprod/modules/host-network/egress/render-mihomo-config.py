#!/usr/bin/env python3
"""Merge an upstream Clash YAML with the ProdPVE92 Mihomo egress overlay."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

try:
    import yaml
except ImportError as exc:
    sys.stderr.write(
        "Missing PyYAML (python3-yaml). Install it on Debian/PVE with: apt-get install -y python3-yaml\n"
    )
    raise SystemExit(1) from exc


INFO_NODE_KEYWORDS = ("剩余流量", "距离下次重置", "套餐到期", "官网：")


def is_info_node(name: str) -> bool:
    """Identify subscription status placeholder entries that are not real proxies."""
    return any(keyword in name for keyword in INFO_NODE_KEYWORDS)


def select_default_group(config: dict) -> str | None:
    """Return the first select/url-test proxy group name if present."""
    groups = config.get("proxy-groups") or []
    for preferred_type in ("select", "url-test", "fallback"):
        for group in groups:
            if isinstance(group, dict) and group.get("type") == preferred_type and group.get("name"):
                return str(group["name"])
    return None


def merge_config(upstream: dict, overlay: dict, *, enforce_artifact_egress: bool = False) -> dict:
    """Apply ProdPVE92 gateway overrides without dropping upstream proxies/rules."""
    merged = dict(upstream)

    scalar_keys = (
        "mixed-port",
        "redir-port",
        "allow-lan",
        "bind-address",
        "mode",
        "log-level",
        "ipv6",
        "find-process-mode",
        "external-controller",
    )
    for key in scalar_keys:
        if key in overlay:
            val = overlay[key]
            # YAML 1.1 parses unquoted 'off' as bool False; Mihomo requires string "off".
            if key == "find-process-mode" and val is False:
                val = "off"
            merged[key] = val

    profile = dict(merged.get("profile") or {})
    profile.update(overlay.get("profile") or {})
    merged["profile"] = profile

    tun = dict(merged.get("tun") or {})
    tun.update(overlay.get("tun") or {})
    merged["tun"] = tun

    if "ntp" in overlay:
        ntp = dict(merged.get("ntp") or {})
        ntp.update(overlay.get("ntp") or {})
        merged["ntp"] = ntp

    updated_groups = []
    for group in merged.get("proxy-groups") or []:
        if not isinstance(group, dict):
            updated_groups.append(group)
            continue
        item = dict(group)
        if item.get("type") in ("url-test", "fallback", "load-balance"):
            url = str(item.get("url") or "")
            if not url or url.startswith("http://"):
                item["url"] = "https://www.gstatic.com/generate_204"
            item["lazy"] = False
            item.setdefault("timeout", 8000)
            if int(item["timeout"]) < 8000:
                item["timeout"] = 8000
            proxies = [p for p in (item.get("proxies") or []) if not is_info_node(str(p))]
            if proxies:
                item["proxies"] = proxies
        updated_groups.append(item)
    if docker_hub_group := overlay.get("docker-hub-proxy-group"):
        proxy_names = [entry["name"] for entry in merged.get("proxies", [])
                       if isinstance(entry, dict) and entry.get("name") and not is_info_node(entry["name"])]
        if not proxy_names:
            raise ValueError("Docker Hub egress requires a non-empty Clash proxy subscription")
        updated_groups = [group for group in updated_groups
                          if not isinstance(group, dict) or group.get("name") != docker_hub_group["name"]]
        updated_groups.append({**docker_hub_group, "proxies": proxy_names})
    if updated_groups:
        merged["proxy-groups"] = updated_groups

    dns = dict(merged.get("dns") or {})
    overlay_dns = overlay.get("dns") or {}
    for key in ("enable", "listen", "enhanced-mode", "ipv6"):
        if key in overlay_dns:
            dns[key] = overlay_dns[key]
    policy = dict(dns.get("nameserver-policy") or {})
    # Put internal domains first while preserving upstream policy entries.
    merged_policy = dict(overlay_dns.get("nameserver-policy") or {})
    merged_policy.update(policy)
    dns["nameserver-policy"] = merged_policy
    merged["dns"] = dns

    sniffer = dict(merged.get("sniffer") or {})
    overlay_sniffer = overlay.get("sniffer") or {}
    if "enable" in overlay_sniffer:
        sniffer["enable"] = overlay_sniffer["enable"]
    skip_domains = list(sniffer.get("skip-domain") or [])
    for domain in overlay_sniffer.get("skip-domain") or []:
        if domain not in skip_domains:
            skip_domains.append(domain)
    if skip_domains:
        sniffer["skip-domain"] = skip_domains
    merged["sniffer"] = sniffer

    default_group = select_default_group(merged)
    rule_providers = dict(merged.get("rule-providers") or {})
    if default_group and rule_providers:
        updated_providers = {}
        for name, provider in rule_providers.items():
            if isinstance(provider, dict):
                item = dict(provider)
                url = str(item.get("url") or "")
                if any(host in url for host in ("github.com", "githubusercontent.com")) and not item.get("proxy"):
                    item["proxy"] = default_group
                updated_providers[name] = item
            else:
                updated_providers[name] = provider
        merged["rule-providers"] = updated_providers

    prepend_rules = [str(r) for r in (overlay.get("prepend-rules") or [])]
    if enforce_artifact_egress:
        artifact_sources = "OR,((SRC-IP-CIDR,172.22.92.0/24),(SRC-IP-CIDR,10.244.0.0/16))"
        for policy in overlay.get("artifact-egress", []):
            exceptions = ",".join(f"(SRC-IP-CIDR,{source})" for source in policy["exceptions"])
            allowed = f"NOT,((OR,({exceptions})))"
            domains = ",".join(f"(DOMAIN-SUFFIX,{domain})" for domain in policy["domains"])
            prepend_rules.append(f"AND,(({artifact_sources}),({allowed}),(OR,({domains}))),REJECT")
    existing_rules = [str(r) for r in (merged.get("rules") or [])]
    combined_rules = []
    seen = set()
    for rule in prepend_rules + existing_rules:
        if rule not in seen:
            seen.add(rule)
            combined_rules.append(rule)
    merged["rules"] = combined_rules

    return merged


def main() -> int:
    parser = argparse.ArgumentParser(description="Render /etc/mihomo/config.yaml from Clash YAML and overlay.")
    parser.add_argument("--upstream", required=True, help="Path to upstream Clash subscription YAML")
    parser.add_argument(
        "--overlay",
        default=str(Path(__file__).with_name("mihomo-overlay.yaml")),
        help="Path to ProdPVE92 overlay YAML",
    )
    parser.add_argument("--output", required=True, help="Output config path (written with 0600 permissions)")
    parser.add_argument("--enforce-artifact-egress", action="store_true",
                        help="Apply the artifact origin rules after phase 05–06 handoff")
    args = parser.parse_args()

    upstream_data = yaml.safe_load(Path(args.upstream).read_text(encoding="utf-8"))
    if not isinstance(upstream_data, dict):
        raise SystemExit(f"Invalid upstream YAML mapping: {args.upstream}")

    overlay_data = yaml.safe_load(Path(args.overlay).read_text(encoding="utf-8"))
    if not isinstance(overlay_data, dict):
        raise SystemExit(f"Invalid overlay YAML mapping: {args.overlay}")

    rendered = merge_config(upstream_data, overlay_data, enforce_artifact_egress=args.enforce_artifact_egress)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        yaml.safe_dump(rendered, handle, allow_unicode=True, sort_keys=False)
    os.chmod(out_path, 0o600)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
