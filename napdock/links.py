"""'Open' links for running containers, built from published ports or a label."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

from .config import LABEL_URL

# Published ports that are almost certainly not web pages: no automatic link.
NON_WEB_PORTS = frozenset({
    21, 22, 23, 25, 53, 110, 143, 389, 445, 465, 587, 993, 995, 1433, 1521, 1883, 2049,
    3306, 5432, 5672, 6379, 8883, 9092, 11211, 27017,
})
HTTPS_PORTS = frozenset({443, 8443})
_DISABLED = frozenset({"none", "false", "off", "no"})


@dataclass(frozen=True)
class PortMapping:
    private: int
    public: int
    proto: str = "tcp"
    ip: str = ""


def parse_ports(raw: Iterable[Mapping[str, Any]] | None) -> tuple[PortMapping, ...]:
    """Docker's `Ports` list -> published TCP ports, de-duplicated (IPv4 and IPv6 both appear)."""
    seen: dict[tuple[int, int], PortMapping] = {}
    for item in raw or []:
        public, private = item.get("PublicPort"), item.get("PrivatePort")
        if not public or not private or str(item.get("Type", "tcp")).lower() != "tcp":
            continue
        seen.setdefault((int(private), int(public)), PortMapping(int(private), int(public), "tcp", str(item.get("IP", ""))))
    return tuple(sorted(seen.values(), key=lambda p: p.public))


def valid_url_template(value: str) -> bool:
    """Only plain http(s) URLs; `{host}` is allowed as a placeholder for the browser's host name."""
    parts = urlsplit(value.strip().replace("{host}", "localhost"))
    return parts.scheme in ("http", "https") and bool(parts.netloc) and "@" not in parts.netloc


def build_links(ports: Iterable[PortMapping], labels: Mapping[str, str]) -> list[dict[str, str]]:
    """Links to show for a RUNNING container. URLs may contain `{host}` (replaced client-side).

    * label `napdock.url=none` -> no links
    * label `napdock.url=<http(s) url>` -> exactly that link
    * otherwise one link per published TCP port that is not a well-known non-web port
    """
    raw = (labels.get(LABEL_URL) or "").strip()
    if raw.lower() in _DISABLED:
        return []
    if raw and valid_url_template(raw):
        return [{"label": "Open", "url": raw}]
    links = []
    for p in ports:
        if p.private in NON_WEB_PORTS:
            continue
        scheme = "https" if p.private in HTTPS_PORTS else "http"
        links.append({"label": f":{p.public}", "url": f"{scheme}://{{host}}:{p.public}/"})
    return links
