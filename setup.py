"""Install and run the migrator container on Windows or Linux using Docker CLI."""
import argparse
import ipaddress
import json
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent
CONTAINER = "ipam-migrator"
IMAGE = "ipam-migrator:local"
LABEL = "io.ipam-migrator.managed"
LAB_NETWORK = "ipam-migration-lab_default"
LAB_PORTS = {8010: "NetBox", 8011: "phpIPAM HTTP", 8443: "phpIPAM HTTPS"}
INTERNAL_PORT = 5000
LOOPBACK = "127.0.0.1"


def docker(*args, capture=True):
    result = subprocess.run(["docker", *args], cwd=ROOT, text=True, encoding="utf-8", errors="replace",
                            stdout=subprocess.PIPE if capture else None, stderr=subprocess.PIPE if capture else None)
    if result.returncode:
        raise RuntimeError((result.stderr or "Falha ao executar o Docker.").strip())
    return result.stdout.strip() if capture else ""


def available(port, address=LOOPBACK):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if os.name == "nt":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind((address, port))
            return True
        except OSError:
            return False


def select_port(requested=None, addresses=(LOOPBACK,)):
    if requested is not None:
        if not all(available(requested, address) for address in addresses):
            raise RuntimeError(f"Porta {requested} ocupada ou indisponível. Escolha outra com --port.")
        return requested
    for port in range(5000, 5100):
        if all(available(port, address) for address in addresses):
            return port
    raise RuntimeError("Nenhuma porta livre entre 5000 e 5099. Informe outra com --port.")


def existing_container():
    output = docker("ps", "-a", "--filter", f"name=^/{CONTAINER}$", "--format", "{{.ID}}")
    if not output:
        return None
    info = json.loads(docker("inspect", "--format",
                             '{{json .Config.Labels}}', output))
    if (info or {}).get(LABEL) != "1":
        raise RuntimeError(f"Já existe um container chamado {CONTAINER} que não pertence a este setup.")
    state = docker("inspect", "--format", "{{.State.Status}}", output)
    if state != "running":
        raise RuntimeError(f"O container {CONTAINER} está em estado {state}. Verifique com docker ps -a.")
    ports = json.loads(docker("inspect", "--format", "{{json .NetworkSettings.Ports}}", output))
    bindings = ports[f"{INTERNAL_PORT}/tcp"]
    return int(bindings[0]["HostPort"]), {item["HostIp"] for item in bindings}


def configuration(path):
    settings = {}
    if not path.is_file():
        return settings
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() in ("PHPIPAM_URL", "NETBOX_URL", "PHPIPAM_CA_BUNDLE"):
            settings[key.strip()] = value.strip().strip('"').strip("'")
    return settings


def lab_mode(settings, requested):
    local = []
    for key in ("PHPIPAM_URL", "NETBOX_URL"):
        url = urlsplit(settings.get(key, ""))
        if url.hostname in ("localhost", "127.0.0.1", "::1"):
            local.append(url.port or (443 if url.scheme == "https" else 80))
    if not requested and not local:
        return False
    if any(port not in LAB_PORTS for port in local):
        raise RuntimeError("Uma URL local usa uma porta externa ao laboratório. Informe uma URL acessível pelo container.")
    if LAB_NETWORK not in docker("network", "ls", "--format", "{{.Name}}").splitlines():
        raise RuntimeError(f"Rede {LAB_NETWORK} indisponível. Inicie o laboratório ou configure URLs acessíveis pelo Docker.")
    members = json.loads(docker("network", "inspect", LAB_NETWORK, "--format", "{{json .Containers}}"))
    names = {member["Name"] for member in (members or {}).values()}
    for port, service in ((8010, "netbox"), (8011, "phpipam"), (8443, "phpipam-https")):
        if (port in local or requested) and f"ipam-migration-lab-{service}-1" not in names:
            raise RuntimeError(f"Serviço {LAB_PORTS[port]} não está ativo na rede do laboratório.")
    return True


def mounts(config, settings):
    args = []
    if os.name == "posix" and os.getuid() != 0:
        args.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
    if config.is_file():
        args.extend(["--mount", f"type=bind,source={config},target=/app/.env.migrator,readonly"])
    bundle = settings.get("PHPIPAM_CA_BUNDLE")
    if bundle:
        path = (config.parent / bundle).resolve()
        if not path.is_file():
            raise RuntimeError("Certificado indicado por PHPIPAM_CA_BUNDLE não encontrado.")
        args.extend(["--mount", f"type=bind,source={path},target=/app/phpipam-ca.crt,readonly",
                     "-e", "IPAM_DOCKER_CA=/app/phpipam-ca.crt"])
    return args


def wait_ready(port, address=LOOPBACK):
    url = f"http://{address}:{port}/operation-status"
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            with client.open(url, timeout=3) as response:
                if response.status == 200 and "running" in json.load(response):
                    return
        except (OSError, ValueError):
            time.sleep(1)
    raise RuntimeError(f"O migrador não respondeu. Verifique docker logs {CONTAINER}.")


def main():
    parser = argparse.ArgumentParser(description="Setup Docker do migrador phpIPAM → NetBox")
    parser.add_argument("--port", type=int, help="porta local desejada, sem troca automática")
    parser.add_argument("--bind", type=ipaddress.IPv4Address, help="IPv4 local adicional para acesso pela rede")
    parser.add_argument("--lab", action="store_true", help="conectar ao laboratório Docker já iniciado")
    parser.add_argument("--config", type=Path, default=ROOT / ".env.migrator", help="arquivo de conexões")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--check", action="store_true", help="consultar as portas sem construir nem iniciar")
    actions.add_argument("--stop", action="store_true", help="parar apenas o container do migrador")
    args = parser.parse_args()
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("A porta deve estar entre 1 e 65535.")
    system = platform.system()
    if system not in ("Windows", "Linux"):
        raise RuntimeError(f"Sistema não suportado pelo setup: {system}.")
    print(f"Sistema: {system} | Docker: {docker('version', '--format', '{{.Server.Version}}')}", flush=True)
    existing = existing_container()
    if args.stop:
        if existing:
            docker("stop", CONTAINER)
        print("Migrador parado.")
        return
    existing, published = existing or (None, set())
    addresses = {LOOPBACK}
    if args.bind is not None:
        if args.bind.is_unspecified or args.bind.is_multicast or args.bind.is_reserved:
            parser.error("Informe o IPv4 da interface de rede do host.")
        addresses.add(str(args.bind))
    elif published:
        addresses = published
    ports = {5000, 5001, *LAB_PORTS}
    if args.port:
        ports.add(args.port)
    if existing:
        ports.add(existing)
    ports.update(port for port in range(5000, 5100) if not available(port))
    for port in sorted(ports):
        label = LAB_PORTS.get(port, "Migrador Docker" if port == existing else "TCP")
        print(f"127.0.0.1:{port} · {label} · {'livre' if available(port) else 'ocupada ou reservada'}")
    print("Portas publicadas pelo Docker:")
    for line in docker("ps", "--format", "{{.Names}} {{.Ports}}").splitlines():
        if "->" in line:
            print("  " + line)
    if existing and args.port and existing != args.port:
        raise RuntimeError(f"O migrador já está na porta {existing}. Use --stop antes de trocar a porta.")
    port = existing or select_port(args.port, addresses)
    for address in sorted(addresses):
        print(f"Migrador: {address}:{port} → container:{INTERNAL_PORT}/tcp", flush=True)
        if address not in published and not available(port, address):
            raise RuntimeError(f"{address}:{port} indisponível. Confira o IP do host e a porta.")
    if existing and addresses != published:
        print("Para mudar a publicação, exporte as decisões e execute --stop antes de iniciar novamente.")
        if args.check:
            return
        raise RuntimeError("A publicação atual usa outros endereços.")
    if existing:
        print("Container já iniciado.")
    else:
        config = args.config.resolve()
        if args.config != ROOT / ".env.migrator" and not config.is_file():
            raise RuntimeError("Arquivo de configuração não encontrado.")
        settings = configuration(config)
        use_lab = lab_mode(settings, args.lab)
        options = mounts(config, settings)
        if use_lab:
            options.extend(["--network", LAB_NETWORK, "-e", "IPAM_DOCKER_LAB=1"])
            print("APIs do laboratório pela rede Docker. Portas 8010, 8011 e 8443 internas ao migrador.")
        if not config.is_file():
            print("Informe as conexões pela tela inicial ou crie .env.migrator a partir do modelo.")
        if not args.check:
            docker("build", "-t", IMAGE, ".", capture=False)
            if not all(available(port, address) for address in addresses):
                raise RuntimeError(f"A porta {port} ficou ocupada durante a construção. Execute o setup novamente.")
            for address in sorted(addresses):
                options.extend(["--publish", f"{address}:{port}:{INTERNAL_PORT}"])
            docker("run", "--detach", "--rm", "--name", CONTAINER, "--label", f"{LABEL}=1",
                   *options, IMAGE)
    if not args.check:
        for address in sorted(addresses):
            wait_ready(port, address)
            print(f"Migrador disponível em http://{address}:{port}")


if __name__ == "__main__":
    if os.name == "nt":
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    try:
        main()
    except FileNotFoundError:
        sys.exit("Docker CLI não encontrado. Instale o Docker e confira o PATH.")
    except (RuntimeError, OSError, ValueError) as exc:
        sys.exit(f"Erro: {exc}")
