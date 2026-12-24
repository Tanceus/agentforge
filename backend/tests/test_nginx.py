import re
from ipaddress import ip_address, ip_network
from pathlib import Path

import yaml

CONF = (Path(__file__).resolve().parents[2] / "frontend" / "nginx.conf").read_text(encoding="utf-8")


def _location(selector: str) -> str:
    match = re.search(rf"location {re.escape(selector)} \{{(.*?)\}}", CONF, re.DOTALL)
    assert match, selector
    return match.group(1)


def test_metrics_are_not_public():
    assert _location("= /metrics").strip() == "return 404;"
    assert "/metrics;" not in CONF.replace("location = /metrics", "")


def test_api_receives_only_the_address_nginx_accepted():
    api = _location("/api/")
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in api
    # Appending would add Caddy's address last, so every visitor would share one rate limit.
    assert "$proxy_add_x_forwarded_for" not in CONF
    assert "real_ip_header X-Forwarded-For;" in CONF


def test_nginx_believes_forwarded_addresses_from_caddy_only():
    root = Path(__file__).resolve().parents[2]
    assert re.findall(r"set_real_ip_from (.+);", CONF) == ["${TRUSTED_PROXY}"]
    # Without Caddy in front, as in development, nothing is trusted.
    assert "ENV TRUSTED_PROXY=127.0.0.1" in (root / "frontend" / "Dockerfile").read_text(encoding="utf-8")

    compose = yaml.safe_load((root / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    caddy = compose["services"]["caddy"]["networks"]["edge"]["ipv4_address"]
    assert compose["services"]["frontend"]["environment"]["TRUSTED_PROXY"] == caddy
    # Docker must not hand Caddy's fixed address to another container.
    pool = compose["networks"]["edge"]["ipam"]["config"][0]
    assert ip_address(caddy) in ip_network(pool["subnet"])
    assert ip_address(caddy) not in ip_network(pool["ip_range"])


def test_nginx_finds_the_api_again_after_it_restarts():
    # nginx looks up a fixed name once, at startup. A variable makes it ask Docker's DNS again.
    assert "resolver 127.0.0.11 valid=10s" in CONF
    assert "set $api http://api:8000;" in CONF
    assert set(re.findall(r"proxy_pass (.+?);", CONF)) == {"$api"}
