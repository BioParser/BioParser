"""The Traefik overlay ships no Basic Auth users: the operator makes the users file.
Each client has a rate limit, and the limit runs before the Basic Auth login."""

import re
from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[1]
_TRAEFIK = _ROOT / "docker" / "traefik"
# An htpasswd entry: a name, a colon, then a hash. Comment lines start with "#".
_HTPASSWD_ENTRY = re.compile(r"^[^#\s:][^:\s]*:\S+$", re.MULTILINE)
_RATE_LIMIT = "bioparser-ratelimit"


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


def _load_compose(path: Path) -> dict[str, Any]:
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=_ComposeSafeLoader)  # noqa: S506
    assert isinstance(data, dict)
    return data


def _http_config() -> dict[str, Any]:
    """The `http` section of the dynamic configuration that the file provider loads."""
    config = yaml.safe_load((_TRAEFIK / "bioparser.yml").read_text(encoding="utf-8"))
    assert isinstance(config, dict)
    http = config["http"]
    assert isinstance(http, dict)
    return http


def _rate_limit() -> dict[str, Any]:
    limit = _http_config()["middlewares"][_RATE_LIMIT]["rateLimit"]
    assert isinstance(limit, dict)
    return limit


def test_the_users_example_holds_no_user() -> None:
    example = (_TRAEFIK / "users.example").read_text(encoding="utf-8")
    assert not _HTPASSWD_ENTRY.search(example)


def test_git_ignores_the_real_users_file() -> None:
    ignored = (_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "docker/traefik/users" in ignored


def test_traefik_reads_the_users_from_the_compose_secret() -> None:
    config = (_TRAEFIK / "bioparser.yml").read_text(encoding="utf-8")
    assert 'usersFile: "/run/secrets/traefik_users"' in config


def test_compose_refuses_traefik_without_a_users_file() -> None:
    compose = (_ROOT / "docker-compose.traefik.yml").read_text(encoding="utf-8")
    assert "${TRAEFIK_USERS_FILE:?" in compose


def test_every_router_runs_headers_first_and_rate_limit_before_basic_auth() -> None:
    # Security headers run first so 429/401/413 also get HSTS/nosniff; Basic Auth comes after the limit.
    routers = _http_config()["routers"]
    assert routers
    for name, router in routers.items():
        mws = router["middlewares"]
        assert mws[0] == "bioparser-headers", name
        assert mws.index(_RATE_LIMIT) < mws.index("bioparser-auth"), name


def test_the_rate_limit_is_on() -> None:
    # Traefik reads `average: 0` (also a missing `average`) as "no limit".
    limit = _rate_limit()
    assert isinstance(limit["average"], int)
    assert limit["average"] >= 1
    assert isinstance(limit["burst"], int)
    assert limit["burst"] >= 1


def test_the_burst_is_at_most_one_second_of_requests() -> None:
    # Traefik deletes the bucket of a client after 1 to 2 seconds with no requests, and
    # the next request starts a full bucket. With a burst larger than one second of
    # `average`, a client that pauses can send more than `average` requests each second.
    limit = _rate_limit()
    assert limit["period"] == "1s"
    assert limit["burst"] <= limit["average"]


def test_the_rate_limit_uses_the_tcp_address_of_the_client() -> None:
    # Without sourceCriterion, Traefik uses the remote address of the connection. The
    # entry point trusts no proxy, and Traefik deletes X-Forwarded-For before the
    # routers. A limit by that header puts all clients in one bucket. Traefik ignores
    # the case of option names, and the test also ignores it.
    assert "sourcecriterion" not in {key.lower() for key in _rate_limit()}


_TRAEFIK_ACME = _ROOT / "docker" / "traefik-acme"
_ACME_OVERLAYS = ("docker-compose.traefik-acme.yml", "docker-compose.traefik-acme-dns.yml")
_ENCODED_FLAGS = (
    "allowEncodedSlash",
    "allowEncodedBackSlash",
    "allowEncodedNullCharacter",
    "allowEncodedSemicolon",
    "allowEncodedPercent",
    "allowEncodedQuestionMark",
    "allowEncodedHash",
)


def _acme_http_config() -> dict[str, Any]:
    config = yaml.safe_load((_TRAEFIK_ACME / "bioparser.yml").read_text(encoding="utf-8"))
    assert isinstance(config, dict)
    http = config["http"]
    assert isinstance(http, dict)
    return http


def _overlay_flags(filename: str) -> dict[str, str]:
    data = yaml.safe_load((_ROOT / filename).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    command = data["services"]["traefik"]["command"]
    flags: dict[str, str] = {}
    for flag in command:
        key, _, value = flag.removeprefix("--").partition("=")
        flags[key] = value
    return flags


def test_acme_router_keeps_rate_limit_basic_auth_and_backend() -> None:
    base = _http_config()
    acme = _acme_http_config()
    assert acme["middlewares"] == base["middlewares"]
    assert acme["services"] == base["services"]
    router = acme["routers"]["bioparser"]
    assert router["entryPoints"] == ["websecure"]
    assert router["middlewares"][0] == "bioparser-headers"
    assert router["middlewares"].index(_RATE_LIMIT) < router["middlewares"].index("bioparser-auth")
    assert router["middlewares"] == base["routers"]["bioparser"]["middlewares"]
    assert router["tls"] == {"certResolver": "letsencrypt"}
    assert 'env "TRAEFIK_DOMAIN"' in router["rule"]


def test_acme_dns_env_example_holds_no_active_variables() -> None:
    lines = (_TRAEFIK_ACME / "dns.env.example").read_text(encoding="utf-8").splitlines()
    active = [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]
    assert active == []


def test_git_and_docker_ignore_acme_secrets_and_state() -> None:
    gitignore = (_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    dockerignore = (_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for pattern in (
        "docker/traefik-acme/dns.env",
        "docker/traefik-acme/dns-secrets/*",
        "!docker/traefik-acme/dns-secrets/.gitkeep",
        "docker/traefik-acme/acme.json",
    ):
        assert pattern in gitignore, pattern
    for pattern in (
        "/docker/traefik-acme/dns.env",
        "/docker/traefik-acme/dns-secrets/",
        "/docker/traefik-acme/acme.json",
    ):
        assert pattern in dockerignore, pattern


def test_traefik_acme_dockerfile_pins_same_base_image_and_creates_letsencrypt_dir() -> None:
    compose = _load_compose(_ROOT / "docker-compose.traefik.yml")
    base_image = compose["services"]["traefik"]["image"]
    dockerfile = (_ROOT / "docker" / "traefik-acme.Dockerfile").read_text(encoding="utf-8")
    assert f"FROM {base_image}" in dockerfile
    assert "chown 65534:65534 /letsencrypt" in dockerfile
    assert "chmod 0700 /letsencrypt" in dockerfile


def test_traefik_strips_basic_auth_sets_security_headers_tls_min_and_body_limit() -> None:
    for path in (_TRAEFIK / "bioparser.yml", _TRAEFIK_ACME / "bioparser.yml"):
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert config["tls"]["options"]["default"]["minVersion"] == "VersionTLS12", path
        middlewares = config["http"]["middlewares"]
        assert middlewares["bioparser-auth"]["basicAuth"]["removeHeader"] is True, path
        headers = middlewares["bioparser-headers"]["headers"]
        assert headers["stsSeconds"] >= 31536000, path
        assert headers["contentTypeNosniff"] is True, path
        assert headers["frameDeny"] is True, path
        assert headers["referrerPolicy"] == "no-referrer", path
        bodylimit = middlewares["bioparser-bodylimit"]["buffering"]
        assert 20 * 1024 * 1024 < bodylimit["maxRequestBodyBytes"] <= 25 * 1024 * 1024, path
        router_mws = config["http"]["routers"]["bioparser"]["middlewares"]
        assert router_mws == [
            "bioparser-headers",
            _RATE_LIMIT,
            "bioparser-auth",
            "bioparser-bodylimit",
        ], path


def test_acme_overlays_require_domain_and_email_and_harden_entrypoints() -> None:
    for filename in _ACME_OVERLAYS:
        raw = (_ROOT / filename).read_text(encoding="utf-8")
        assert "${TRAEFIK_DOMAIN:?" in raw, filename
        assert "${TRAEFIK_ACME_EMAIL:?" in raw, filename
        flags = _overlay_flags(filename)
        assert flags["certificatesresolvers.letsencrypt.acme.storage"] == "/letsencrypt/acme.json"
        assert flags["providers.file.filename"] == "/etc/traefik/acme-conf.d/bioparser.yml"
        assert flags["entrypoints.websecure.http.aliasHeadersStrategy"] == "delete"
        assert flags["entrypoints.ping.http.aliasHeadersStrategy"] == "delete"
        for opt in _ENCODED_FLAGS:
            assert flags[f"entrypoints.websecure.http.encodedCharacters.{opt}"] == "false", (
                filename,
                opt,
            )
        # Mount only bioparser.yml, never the parent directory containing dns.env / dns-secrets.
        data = yaml.safe_load(raw)
        volumes = data["services"]["traefik"]["volumes"]
        assert "./docker/traefik-acme/bioparser.yml:/etc/traefik/acme-conf.d/bioparser.yml:ro" in (
            volumes
        )
        assert "traefik-acme:/letsencrypt" in volumes


def test_http01_overlay_redirects_http_to_https_and_enables_http_challenge() -> None:
    flags = _overlay_flags("docker-compose.traefik-acme.yml")
    assert flags["entrypoints.web.address"] == ":80"
    assert flags["entrypoints.web.http.aliasHeadersStrategy"] == "delete"
    assert flags["entrypoints.web.http.redirections.entrypoint.to"] == "websecure"
    assert flags["entrypoints.web.http.redirections.entrypoint.scheme"] == "https"
    assert flags["entrypoints.web.http.redirections.entrypoint.permanent"] == "true"
    assert flags["certificatesresolvers.letsencrypt.acme.httpchallenge"] == "true"
    assert flags["certificatesresolvers.letsencrypt.acme.httpchallenge.entrypoint"] == "web"
    assert "certificatesresolvers.letsencrypt.acme.dnschallenge" not in flags


def test_dns01_overlay_keeps_http_closed_and_enables_dns_challenge() -> None:
    raw = (_ROOT / "docker-compose.traefik-acme-dns.yml").read_text(encoding="utf-8")
    assert "${TRAEFIK_ACME_DNS_PROVIDER:?" in raw
    assert "${TRAEFIK_ACME_DNS_ENV_FILE:?" in raw
    data = yaml.safe_load(raw)
    assert "ports" not in data["services"]["traefik"]
    flags = _overlay_flags("docker-compose.traefik-acme-dns.yml")
    assert "entrypoints.web.address" not in flags
    assert flags["certificatesresolvers.letsencrypt.acme.dnschallenge"] == "true"
    assert flags["certificatesresolvers.letsencrypt.acme.dnschallenge.provider"] == (
        "${TRAEFIK_ACME_DNS_PROVIDER}"
    )
    assert "certificatesresolvers.letsencrypt.acme.httpchallenge" not in flags
