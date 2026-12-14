"""Traefik on OKD (manifests/traefik/) keeps the rate limit of Compose behind the router."""

import ipaddress
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
TRAEFIK = ROOT / "manifests" / "traefik"
COMPOSE_DYNAMIC = ROOT / "docker" / "traefik" / "bioparser.yml"
RATE_LIMIT = "bioparser-ratelimit"
NOT_ON_THE_INTERNET = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")


class _ComposeSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that accepts Docker Compose v2 !reset and !override tags."""


def _construct_compose_tag(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_scalar(node)  # type: ignore[arg-type]


_ComposeSafeLoader.add_constructor("!reset", _construct_compose_tag)
_ComposeSafeLoader.add_constructor("!override", _construct_compose_tag)


def _load(path: Path) -> dict[str, Any]:
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=_ComposeSafeLoader)  # noqa: S506
    assert isinstance(data, dict)
    return data


def _static() -> dict[str, Any]:
    return _load(TRAEFIK / "traefik.yml")


def _http() -> dict[str, Any]:
    http: dict[str, Any] = _load(TRAEFIK / "bioparser.yml")["http"]
    return http


def _objects(kind: str) -> list[dict[str, Any]]:
    objects = []
    for path in sorted((ROOT / "manifests").rglob("*.yaml")):
        documents = yaml.safe_load_all(path.read_text(encoding="utf-8"))
        objects += [item for item in documents if item and item["kind"] == kind]
    return objects


def _deployment() -> dict[str, Any]:
    [deployment] = [d for d in _objects("Deployment") if d["metadata"]["name"] == "traefik"]
    return deployment


def _service(name: str) -> dict[str, Any]:
    [service] = [s for s in _objects("Service") if s["metadata"]["name"] == name]
    return service


def test_the_rate_limit_body_limit_and_headers_match_compose_without_basic_auth() -> None:
    compose = _load(COMPOSE_DYNAMIC)["http"]
    okd = _http()
    for key in ("average", "period", "burst"):
        okd_limit = okd["middlewares"][RATE_LIMIT]["rateLimit"]
        assert okd_limit[key] == compose["middlewares"][RATE_LIMIT]["rateLimit"][key], key
    assert (
        okd["middlewares"]["bioparser-bodylimit"] == compose["middlewares"]["bioparser-bodylimit"]
    )
    okd_headers = okd["middlewares"]["bioparser-headers"]["headers"]
    compose_headers = compose["middlewares"]["bioparser-headers"]["headers"]
    for key in (
        "stsSeconds",
        "stsIncludeSubdomains",
        "contentTypeNosniff",
        "frameDeny",
        "referrerPolicy",
    ):
        assert okd_headers[key] == compose_headers[key], key
    assert okd_headers["forceSTSHeader"] is True
    assert okd["routers"].keys() == compose["routers"].keys()
    # Compose also has Basic Auth. OKD has no login in Traefik: the API key is the only login.
    for name, router in okd["routers"].items():
        assert router["middlewares"] == ["bioparser-headers", RATE_LIMIT, "bioparser-bodylimit"], (
            name
        )
    assert okd["middlewares"].keys() == {RATE_LIMIT, "bioparser-bodylimit", "bioparser-headers"}
    assert okd["services"] == compose["services"]


def test_the_routers_take_plain_http_from_the_router() -> None:
    # A router with a tls section accepts only TLS requests. The OpenShift router ends TLS.
    entry_points = _static()["entryPoints"]
    for name, router in _http()["routers"].items():
        assert "tls" not in router, name
        for entry_point in router["entryPoints"]:
            # The container user of OKD is not root: no port below 1024.
            port = int(entry_points[entry_point]["address"].rsplit(":", 1)[1])
            assert port >= 1024, entry_point


def test_the_rate_limit_reads_the_client_address_that_the_router_writes() -> None:
    criterion = _http()["middlewares"][RATE_LIMIT]["rateLimit"]["sourceCriterion"]
    assert criterion == {"ipStrategy": {"depth": 1}}
    headers = _static()["entryPoints"]["web"]["forwardedHeaders"]
    assert "insecure" not in headers
    networks = [ipaddress.IPv4Network(cidr) for cidr in headers["trustedIPs"]]
    assert networks
    # Only the private ranges of RFC 1918 and the shared range of RFC 6598: the router has
    # such an address, and a client on the internet has not.
    allowed = [ipaddress.IPv4Network(cidr) for cidr in NOT_ON_THE_INTERNET]
    assert all(any(network.subnet_of(a) for a in allowed) for network in networks), networks


def test_each_entry_point_deletes_the_alias_headers() -> None:
    # The default "keep" forwards X_Api_Key, which CGI, WSGI and PHP servers read as X-Api-Key.
    # Traefik 3.8 logs a warning for each entry point without the setting.
    for name, entry_point in _static()["entryPoints"].items():
        assert entry_point["http"]["aliasHeadersStrategy"] == "delete", name


def test_the_api_entry_point_refuses_the_encoded_path_characters() -> None:
    # Uvicorn decodes %2F and the others: then Traefik and the API read a different path.
    encoded = _static()["entryPoints"]["web"]["http"]["encodedCharacters"]
    assert set(encoded) == {
        "allowEncodedSlash",
        "allowEncodedBackSlash",
        "allowEncodedNullCharacter",
        "allowEncodedSemicolon",
        "allowEncodedPercent",
        "allowEncodedQuestionMark",
        "allowEncodedHash",
    }
    assert not any(encoded.values()), encoded


def _compose_flags() -> dict[str, str]:
    command = _load(ROOT / "docker-compose.traefik.yml")["services"]["traefik"]["command"]
    flags: dict[str, str] = {}
    for flag in command:
        key, _, value = flag.removeprefix("--").partition("=")
        flags[key] = value
    return flags


def test_compose_has_the_header_and_path_settings_of_okd() -> None:
    flags = _compose_flags()
    entry_points = {
        key.split(".")[1] for key in flags if re.fullmatch(r"entrypoints\.\w+\.address", key)
    }
    assert entry_points == {"websecure", "ping"}
    for name in entry_points:
        assert flags[f"entrypoints.{name}.http.aliasHeadersStrategy"] == "delete", name
    # The entry point of the API: web on OKD, websecure in Compose.
    for option, value in _static()["entryPoints"]["web"]["http"]["encodedCharacters"].items():
        assert flags[f"entrypoints.websecure.http.encodedCharacters.{option}"] == str(value).lower()


def test_traefik_loads_one_file_and_does_not_watch_it() -> None:
    # A ConfigMap folder has a ..<time> subfolder: a folder provider loads the file twice.
    file_provider = _static()["providers"]["file"]
    assert file_provider == {"filename": "/etc/traefik/bioparser.yml", "watch": False}
    [container] = _deployment()["spec"]["template"]["spec"]["containers"]
    assert container["args"] == ["--configFile=/etc/traefik/traefik.yml"]
    [mount] = [m for m in container["volumeMounts"] if m["name"] == "config"]
    assert mount["mountPath"] == "/etc/traefik"


def test_traefik_mounts_no_secret() -> None:
    # Without Basic Auth, Traefik reads no users file.
    pod = _deployment()["spec"]["template"]["spec"]
    assert [v["name"] for v in pod["volumes"] if "secret" in v or "projected" in v] == []


def test_the_image_is_the_compose_image() -> None:
    compose = _load(ROOT / "docker-compose.traefik.yml")["services"]["traefik"]
    [container] = _deployment()["spec"]["template"]["spec"]["containers"]
    assert container["image"] == compose["image"]


def test_only_the_route_reaches_the_api_through_traefik() -> None:
    [route] = _objects("Route")
    assert route["spec"]["to"] == {"kind": "Service", "name": "traefik"}
    annotations = route["metadata"]["annotations"]
    assert annotations["haproxy.router.openshift.io/set-forwarded-headers"] == "replace"
    [port] = _service("traefik")["spec"]["ports"]
    assert route["spec"]["port"]["targetPort"] == port["targetPort"]
    # Traefik sends the requests to Service bioparser.
    [api_port] = _service("bioparser")["spec"]["ports"]
    url = _http()["services"]["bioparser"]["loadBalancer"]["servers"][0]["url"]
    assert url == f"http://bioparser:{api_port['port']}"


def test_the_ping_port_is_only_for_the_probes() -> None:
    # The Route reaches each port of the Service, and the ping entry point has no rate limit.
    ping_port = int(_static()["entryPoints"]["ping"]["address"].rsplit(":", 1)[1])
    service_ports = {port["targetPort"] for port in _service("traefik")["spec"]["ports"]}
    assert ping_port not in service_ports
    [container] = _deployment()["spec"]["template"]["spec"]["containers"]
    for probe in ("readinessProbe", "livenessProbe"):
        assert container[probe]["httpGet"] == {"path": "/ping", "port": ping_port}, probe
