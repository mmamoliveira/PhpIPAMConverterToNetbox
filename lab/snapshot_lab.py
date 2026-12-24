"""Create and restore reusable database snapshots of the Docker laboratory."""
import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from restore_lab import ROOT, COMPOSE, DOCKER_ENV, read_env, run, database_counts

SNAPSHOTS = ROOT / "snapshots"
SERVICES = ("netbox-worker", "netbox", "phpipam")
FILES = ("netbox.dump", "phpipam.sql.gz")


def active_databases():
    config = read_env()
    netbox = run("exec", "-T", "netbox", "printenv", "DB_NAME", capture=True).strip()
    phpipam = run("exec", "-T", "phpipam", "printenv", "IPAM_DATABASE_NAME", capture=True).strip()
    if netbox != config.get("NETBOX_ACTIVE_DATABASE", "netbox"):
        raise RuntimeError("O banco ativo do NetBox difere do configurado no .env.")
    if phpipam != config.get("PHPIPAM_ACTIVE_DATABASE", "phpipam"):
        raise RuntimeError("O banco ativo do phpIPAM difere do configurado no .env.")
    if any(not re.fullmatch(r"[A-Za-z0-9_]+", value) for value in (netbox, phpipam)):
        raise RuntimeError("Nome de banco inválido.")
    return netbox, phpipam


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            sha.update(chunk)
    return sha.hexdigest()


def dump_mysql(database, path):
    command = [*COMPOSE, "exec", "-T", "phpipam-db", "sh", "-c",
               'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb-dump -u root '
               '--single-transaction --hex-blob --routines --events --triggers "$1"',
               "sh", database]
    with subprocess.Popen(command, cwd=ROOT, env=DOCKER_ENV, stdout=subprocess.PIPE) as process:
        with gzip.open(path, "wb", compresslevel=6) as target:
            shutil.copyfileobj(process.stdout, target)
        if process.wait():
            raise RuntimeError("Falha ao exportar o banco do phpIPAM.")


def create_snapshot(folder):
    if folder.exists():
        raise RuntimeError(f"O snapshot {folder.name} já existe. Escolha um nome diferente.")
    folder.parent.mkdir(parents=True, exist_ok=True)
    temporary = folder.with_name(folder.name + ".partial")
    if temporary.exists():
        raise RuntimeError(f"Existe uma captura incompleta em {temporary}. Escolha outro nome.")
    temporary.mkdir()
    netbox, phpipam = active_databases()
    print("Pausando as aplicações para capturar os dois bancos...", flush=True)
    try:
        run("stop", *SERVICES)
        print("Exportando NetBox...", flush=True)
        with (temporary / "netbox.dump").open("wb") as output:
            subprocess.run([*COMPOSE, "exec", "-T", "netbox-db", "pg_dump", "-U", "netbox",
                            "-Fc", "-Z", "6", netbox], cwd=ROOT, env=DOCKER_ENV,
                           stdout=output, check=True)
        print("Exportando phpIPAM...", flush=True)
        dump_mysql(phpipam, temporary / "phpipam.sql.gz")
        manifest = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "databases": {"netbox": netbox, "phpipam": phpipam},
            "versions": {"netbox": "4.1.10", "phpipam": "1.8.3"},
            "counts": database_counts(netbox, phpipam),
            "files": {name: {"bytes": (temporary / name).stat().st_size,
                             "sha256": digest(temporary / name)} for name in FILES},
        }
        if any(entry["bytes"] == 0 for entry in manifest["files"].values()):
            raise RuntimeError("Um dos arquivos de backup está vazio.")
        (temporary / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        temporary.rename(folder)
    finally:
        print("Retomando as aplicações...", flush=True)
        run("start", "--wait", "--wait-timeout", "300", *SERVICES)
    print(f"Snapshot criado em {folder}", flush=True)
    print(json.dumps(manifest["counts"], indent=2), flush=True)


def verify_snapshot(folder):
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    for name in FILES:
        path = folder / name
        entry = manifest["files"][name]
        if path.stat().st_size != entry["bytes"] or digest(path) != entry["sha256"]:
            raise RuntimeError(f"Arquivo de snapshot alterado ou corrompido: {name}")
    print(f"Integridade do snapshot {folder.name}: OK.", flush=True)
    print(json.dumps(manifest["counts"], indent=2), flush=True)
    return manifest


def restore_snapshot(folder, stage_only=False):
    verify_snapshot(folder)
    command = [sys.executable, str(ROOT / "restore_lab.py"), "--netbox",
               str(folder / "netbox.dump"), "--phpipam", str(folder / "phpipam.sql.gz"),
               "--expected-manifest", str(folder / "manifest.json")]
    if stage_only:
        command.append("--stage-only")
    subprocess.run(command, cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    for action in ("create", "verify", "restore"):
        sub = subparsers.add_parser(action)
        sub.add_argument("--name", default="baseline", help="Nome do snapshot (padrão: baseline)")
        if action == "restore":
            sub.add_argument("--stage-only", action="store_true", help="Valida em bancos novos sem ativá-los")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.name):
        parser.error("Use somente letras, números, hífen ou underscore no nome.")
    folder = SNAPSHOTS / args.name
    try:
        if args.action == "create":
            create_snapshot(folder)
        elif args.action == "verify":
            verify_snapshot(folder)
        else:
            restore_snapshot(folder, args.stage_only)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"Falha: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
