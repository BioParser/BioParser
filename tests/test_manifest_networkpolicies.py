"""The NetworkPolicies of manifests/networkpolicies/ allow only the connections of the table.

A new Service fails the test until it has an allow policy and a row in CONNECTIONS.
"""

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

MANIFESTS = Path(__file__).resolve().parents[1] / "manifests"
# Local secret copy only. Git ignores it.
LOCAL_COPIES = {"bioparser-secret.yaml"}
DENY = "deny-all-ingress"
ROUTER = "router"
# The OpenShift router. Without a podSelector key: OVN-Kubernetes then also matches a router on
# the host network, whose namespace openshift-host-network has the same label.
ROUTER_PEER = {
    "namespaceSelector": {"matchLabels": {"policy-group.network.openshift.io/ingress": ""}}
}
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet"}
# (Service, pod port) -> the workloads (metadata.name) that connect, or ROUTER.
CONNECTIONS = {
    ("traefik", 8080): {ROUTER},
    ("bioparser", 8080): {"traefik", "parser-worker", "extractor-worker"},
    ("postgres", 5432): {"bioparser-api-dep", "parser-worker", "extractor-worker"},
    ("redis", 6379): {"bioparser-api-dep", "parser-worker", "extractor-worker"},
    ("mineru", 8000): {"parser-worker"},
    ("vllm-server", 8000): {"extractor-worker"},
    ("loki", 3100): {"alloy", "grafana"},
}

type Object = dict[str, Any]


def load() -> list[Object]:
    objects: list[Object] = []
    for path in sorted(MANIFESTS.rglob("*.yaml")):
        if path.name not in LOCAL_COPIES:
            text = path.read_text(encoding="utf-8")
            objects += [item for item in yaml.safe_load_all(text) if item]
    return objects


def _workloads(objects: list[Object]) -> dict[str, Object]:
    """Workload name -> its pod template."""
    return {
        o["metadata"]["name"]: o["spec"]["template"] for o in objects if o["kind"] in WORKLOAD_KINDS
    }


def _matches(labels: dict[str, str], selector: dict[str, str]) -> bool:
    return bool(selector) and selector.items() <= labels.items()


def _selected(workloads: dict[str, Object], selector: dict[str, str]) -> set[str]:
    return {
        name
        for name, template in workloads.items()
        if _matches(template["metadata"].get("labels", {}), selector)
    }


def _pod_port(service_port: Object, templates: list[Object]) -> int | None:
    target = service_port.get("targetPort", service_port["port"])
    if isinstance(target, int):
        return target
    for template in templates:
        for container in template["spec"]["containers"]:
            for port in container.get("ports", []):
                if port.get("name") == target:
                    return int(port["containerPort"])
    return None


def _clients(
    name: str, peers: list[Object], workloads: dict[str, Object]
) -> tuple[set[str], list[str]]:
    """The client names of one rule, and the problems of its peers."""
    clients: set[str] = set()
    problems: list[str] = []
    for peer in peers:
        if peer == ROUTER_PEER:
            clients.add(ROUTER)
            continue
        labels = peer.get("podSelector", {}).get("matchLabels", {})
        if (
            peer.keys() != {"podSelector"}
            or peer["podSelector"].keys() != {"matchLabels"}
            or not labels
        ):
            problems.append(
                f"{name}: a peer accepts traffic from all pods or other namespaces: {peer}"
            )
            continue
        matched = _selected(workloads, labels)
        if not matched:
            problems.append(f"{name}: a peer matches no pod: {labels}")
        clients |= matched
    return clients, problems


type Allowed = list[tuple[set[str], int, set[str]]]  # (server workloads, pod port, clients)


def _deny_problems(policies: list[Object]) -> list[str]:
    denies = [p for p in policies if p["metadata"]["name"] == DENY]
    if not denies:
        return [f"the deny policy {DENY} is missing"]
    expected = {"podSelector": {}, "policyTypes": ["Ingress"], "ingress": []}
    if any({**p["spec"], "ingress": p["spec"].get("ingress") or []} != expected for p in denies):
        return [f"the deny policy {DENY} is changed"]
    return []


def _allow_problems(
    policies: list[Object], workloads: dict[str, Object]
) -> tuple[list[str], Allowed]:
    """The problems of the allow policies, and what they allow."""
    found: list[str] = []
    allowed: Allowed = []
    for policy in policies:
        name, spec = policy["metadata"]["name"], policy["spec"]
        if name == DENY:
            continue
        if spec.get("policyTypes") != ["Ingress"]:
            # Egress without rules blocks all egress, also DNS.
            found.append(f"{name}: policyTypes must be [Ingress]")
        selector = spec.get("podSelector", {})
        servers = set()
        if selector.keys() == {"matchLabels"}:
            servers = _selected(workloads, selector["matchLabels"])
        if not servers:
            found.append(f"{name}: the podSelector must select pods by matchLabels")
        for rule in spec.get("ingress") or [{}]:
            clients, peer_problems = _clients(name, rule.get("from") or [{}], workloads)
            found += peer_problems
            if not rule.get("ports"):
                found.append(f"{name}: a rule without ports accepts each port")
            for port in rule.get("ports") or []:
                # A quoted port is a port name, and endPort opens a range of ports.
                if (
                    port.keys() - {"port", "protocol"}
                    or not isinstance(port.get("port"), int)
                    or port.get("protocol", "TCP") != "TCP"
                ):
                    found.append(f"{name}: the port must be a TCP port number: {port}")
                    continue
                allowed.append((servers, port["port"], clients))
    return found, allowed


def _service_problems(
    objects: list[Object], workloads: dict[str, Object], allowed: Allowed
) -> list[str]:
    found: list[str] = []
    used: set[int] = set()  # the indexes of the allowed entries that a row of the table uses
    for service in (o for o in objects if o["kind"] == "Service"):
        name = service["metadata"]["name"]
        selected = _selected(workloads, service["spec"].get("selector", {}))
        templates = [workloads[w] for w in sorted(selected)]
        for service_port in service["spec"]["ports"]:
            pod_port = _pod_port(service_port, templates)
            accepted: set[str] = set()
            for index, (servers, port, clients) in enumerate(allowed):
                if selected and selected <= servers and port == pod_port:
                    accepted |= clients
                    used.add(index)
            expected = CONNECTIONS.get((name, pod_port)) if pod_port is not None else None
            if expected is None:
                found.append(f"Service {name} port {pod_port} has no row in CONNECTIONS")
            elif accepted != expected:
                missing, extra = sorted(expected - accepted), sorted(accepted - expected)
                found.append(
                    f"Service {name} port {pod_port}: no allow policy for {missing}, "
                    f"too wide for {extra}"
                )
    # A policy can also open a port that no Service uses, or a pod without a Service.
    for index, (servers, port, _) in enumerate(allowed):
        if index not in used:
            found.append(f"port {port} of {sorted(servers)} is open, but it is not in CONNECTIONS")
    return found


def _route_problems(objects: list[Object]) -> list[str]:
    found: list[str] = []
    for route in (o for o in objects if o["kind"] == "Route"):
        target = (route["spec"]["to"]["name"], route["spec"]["port"]["targetPort"])
        if ROUTER not in CONNECTIONS.get(target, set()):
            found.append(f"Route {route['metadata']['name']}: {target} does not accept the router")
    return found


def problems(objects: list[Object]) -> list[str]:
    workloads = _workloads(objects)
    policies = [o for o in objects if o["kind"] == "NetworkPolicy"]
    allow_problems, allowed = _allow_problems(policies, workloads)
    return [
        *_deny_problems(policies),
        *allow_problems,
        *_service_problems(objects, workloads, allowed),
        *_route_problems(objects),
    ]


def _policy(objects: list[Object], name: str) -> Object:
    [policy] = [
        o for o in objects if o["kind"] == "NetworkPolicy" and o["metadata"]["name"] == name
    ]
    return policy


def test_the_policies_allow_only_the_connections_of_the_table() -> None:
    assert problems(load()) == []


def test_the_deny_policy_selects_every_pod_and_allows_nothing() -> None:
    deny = _policy(load(), DENY)
    assert deny["spec"] == {"podSelector": {}, "policyTypes": ["Ingress"]}


def _remove_deny(objects: list[Object]) -> None:
    objects.remove(_policy(objects, DENY))


def _remove_mineru(objects: list[Object]) -> None:
    objects.remove(_policy(objects, "allow-mineru"))


def _first_rule(objects: list[Object], name: str) -> Object:
    rule: Object = _policy(objects, name)["spec"]["ingress"][0]
    return rule


def _open_grafana(objects: list[Object]) -> None:
    policy = copy.deepcopy(_policy(objects, "allow-mineru"))
    policy["metadata"]["name"] = "allow-grafana"
    policy["spec"]["podSelector"] = {"matchLabels": {"app": "grafana"}}
    policy["spec"]["ingress"][0]["ports"] = [{"protocol": "TCP", "port": 3000}]
    objects.append(policy)


MUTATIONS: dict[str, tuple[Callable[[list[Object]], None], str]] = {
    "no deny policy": (_remove_deny, "is missing"),
    "a peer for all pods": (
        lambda o: _first_rule(o, "allow-redis")["from"].append({"podSelector": {}}),
        "accepts traffic from all pods",
    ),
    "a peer for all namespaces": (
        lambda o: _first_rule(o, "allow-redis")["from"].append({"namespaceSelector": {}}),
        "accepts traffic from all pods",
    ),
    "an ipBlock": (
        lambda o: _first_rule(o, "allow-redis")["from"].append({"ipBlock": {"cidr": "0.0.0.0/0"}}),
        "accepts traffic from all pods",
    ),
    "a rule without from": (
        lambda o: _first_rule(o, "allow-postgres").pop("from"),
        "accepts traffic from all pods",
    ),
    "a missing allow policy": (_remove_mineru, "Service mineru port 8000: no allow policy"),
    "a label typo": (
        lambda o: _first_rule(o, "allow-redis")["from"][0].update(
            {"podSelector": {"matchLabels": {"app": "api"}}}
        ),
        "matches no pod",
    ),
    "a podSelector beside the router": (
        lambda o: _first_rule(o, "allow-traefik")["from"][0].update({"podSelector": {}}),
        "accepts traffic from all pods",
    ),
    "egress": (
        lambda o: _policy(o, "allow-vllm")["spec"]["policyTypes"].append("Egress"),
        "policyTypes must be [Ingress]",
    ),
    "a rule without ports": (
        lambda o: _first_rule(o, "allow-loki").pop("ports"),
        "accepts each port",
    ),
    "an extra port": (
        lambda o: _first_rule(o, "allow-postgres")["ports"].append({"protocol": "TCP", "port": 22}),
        "port 22 of ['postgres'] is open, but it is not in CONNECTIONS",
    ),
    "a port range": (
        lambda o: _first_rule(o, "allow-redis")["ports"][0].update({"endPort": 65535}),
        "must be a TCP port number",
    ),
    "a policy for a pod without a Service": (
        _open_grafana,
        "is open, but it is not in CONNECTIONS",
    ),
    "a quoted port": (
        lambda o: _first_rule(o, "allow-redis")["ports"][0].update({"port": "6379"}),
        "must be a TCP port number",
    ),
}


@pytest.mark.parametrize("mutation", MUTATIONS)
def test_each_wrong_policy_fails(mutation: str) -> None:
    change, message = MUTATIONS[mutation]
    objects = copy.deepcopy(load())
    change(objects)
    assert any(message in problem for problem in problems(objects)), problems(objects)
