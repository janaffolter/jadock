import pytest

from napdock.links import PortMapping, build_links, parse_ports, valid_url_template


def raw(private, public, typ="tcp", ip="0.0.0.0"):
    return {"IP": ip, "PrivatePort": private, "PublicPort": public, "Type": typ}


def test_parse_ports_keeps_published_tcp_only_and_dedupes_ipv4_ipv6():
    ports = parse_ports([
        raw(80, 8081), raw(80, 8081, ip="::"),      # same mapping on IPv4 and IPv6
        raw(53, 5353, "udp"),                       # udp: ignored
        {"PrivatePort": 9000, "Type": "tcp"},       # exposed but not published: ignored
        raw(3000, 3001),
    ])
    assert [(p.private, p.public) for p in ports] == [(3000, 3001), (80, 8081)]  # sorted by published port
    assert parse_ports(None) == ()


def test_auto_links_use_a_host_placeholder_and_the_public_port():
    assert build_links([PortMapping(80, 8081)], {}) == [{"label": ":8081", "url": "http://{host}:8081/"}]


def test_https_for_443_and_8443():
    assert build_links([PortMapping(443, 8443)], {})[0]["url"] == "https://{host}:8443/"
    assert build_links([PortMapping(8443, 9443)], {})[0]["url"].startswith("https://")


def test_database_ports_get_no_automatic_link():
    assert build_links([PortMapping(5432, 5432), PortMapping(6379, 6379), PortMapping(22, 2222)], {}) == []


def test_url_label_overrides_ports():
    labels = {"napdock.url": "http://{host}:8081/admin"}
    assert build_links([PortMapping(80, 8081), PortMapping(81, 9000)], labels) == [
        {"label": "Open", "url": "http://{host}:8081/admin"}]


@pytest.mark.parametrize("value", ["none", "false", "OFF"])
def test_url_label_can_disable_links(value):
    assert build_links([PortMapping(80, 8081)], {"napdock.url": value}) == []


@pytest.mark.parametrize("bad", [
    "javascript:alert(1)", "data:text/html,hi", "ftp://x/y", "//evil.example", "http://user@evil.example/", "not a url", "http://",
])
def test_unsafe_or_invalid_url_labels_are_ignored(bad):
    assert not valid_url_template(bad)
    # falls back to the automatic link instead of rendering the bad value
    assert build_links([PortMapping(80, 8081)], {"napdock.url": bad}) == [{"label": ":8081", "url": "http://{host}:8081/"}]


def test_no_ports_no_links():
    assert build_links([], {}) == []


# --- through the API -------------------------------------------------------------------
def test_api_links_for_running_containers_including_napdock_itself(client):
    by_name = {c["name"]: c for c in client.get("/api/containers").json()}
    assert by_name["web"]["links"] == [{"label": ":8081", "url": "http://{host}:8081/"}]
    assert by_name["db"]["running"] is False and by_name["db"]["links"] == []  # stopped: nothing to connect to
    me = by_name["napdock"]  # Napdock's own URL is shown even though it is protected / is_self
    assert me["is_self"] and me["links"] == [{"label": ":8080", "url": "http://{host}:8080/"}]


def test_page_has_both_layouts_and_builds_links_safely():
    from napdock.api import INDEX_HTML
    assert 'id="view-cards"' in INDEX_HTML and 'id="view-list"' in INDEX_HTML
    assert 'rel = "noopener noreferrer"' in INDEX_HTML
