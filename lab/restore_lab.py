"""Restore database dumps into the isolated Docker lab."""
import argparse
from contextlib import contextmanager
from datetime import datetime
import gzip
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parent
ENV_FILE = ROOT / ".env"
COMPOSE = ["docker", "compose", "-p", "ipam-migration-lab",
           "--env-file", str(ENV_FILE), "-f", str(ROOT / "compose.yaml")]
ACTIVE_KEYS = ("NETBOX_ACTIVE_DATABASE", "PHPIPAM_ACTIVE_DATABASE", "NETBOX_ACTIVE_REDIS_DB")
DOCKER_ENV = {key: value for key, value in os.environ.items() if key not in ACTIVE_KEYS}


def run(*args, capture=False):
    return subprocess.run([*COMPOSE, *args], cwd=ROOT, env=DOCKER_ENV, check=True,
                          stdout=subprocess.PIPE if capture else None, text=capture).stdout


def stream_to(service, command, chunks, options=()):
    """Pass bytes through stdin without decoding SQL or loading the whole dump."""
    with subprocess.Popen([*COMPOSE, "exec", "-T", *options, service, *command],
                          cwd=ROOT, env=DOCKER_ENV, stdin=subprocess.PIPE) as process:
        try:
            for chunk in chunks:
                process.stdin.write(chunk)
        except BrokenPipeError:
            pass
        except BaseException:
            process.kill()
            raise
        finally:
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
        if process.wait():
            raise RuntimeError(f"Falha durante a restauração em {service}.")


@contextmanager
def open_dump(path):
    with path.open("rb") as raw:
        if raw.read(2) == b"\x1f\x8b":
            raw.seek(0)
            with gzip.GzipFile(fileobj=raw) as decompressed:
                yield decompressed
        else:
            raw.seek(0)
            yield raw


def file_chunks(source):
    while chunk := source.read(1024 * 1024):
        yield chunk


def postgres_sql(source):
    # Regular pg_dump SQL is database-scoped; cluster dumps can switch databases.
    forbidden = re.compile(rb"^\s*(?:\\(?:connect|c)(?:\s|$)|(?:CREATE|DROP|ALTER)\s+DATABASE\b)", re.I)
    for line in source:
        if forbidden.match(line):
            raise RuntimeError("O SQL PostgreSQL contém comandos de banco/cluster. Exporte somente a base NetBox, sem --create.")
        yield line


MYSQL_DATABASE = re.compile(
    rb"^\s*(?:(?:CREATE|DROP)\s+DATABASE\s+(?:/\*!\d+\s+)?(?:IF\s+(?:NOT\s+)?EXISTS\s*(?:\*/\s*)?)?|USE\s+)"
    rb"(?P<name>`[^`]+`|[\w$-]+)", re.I
)


def mariadb_sql(source):
    """Accept single-database dumps with or without mysqldump --databases."""
    original_name = None
    for line in source:
        match = MYSQL_DATABASE.match(line)
        if match:
            name = match.group("name").strip(b"`").lower()
            if original_name is not None and name != original_name:
                raise RuntimeError("O SQL MariaDB contém mais de um banco de dados. Exporte somente o phpIPAM.")
            original_name = name
            # The destination is already created and selected by the client.
            continue
        yield line


def pg_query(database, sql):
    return run("exec", "-T", "netbox-db", "psql", "-X", "-U", "netbox",
               "-d", database, "-v", "ON_ERROR_STOP=1", "-At", "-c", sql, capture=True).strip()


def mysql_root(sql):
    return run("exec", "-T", "phpipam-db", "sh", "-c",
               'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb -u root -N -B -e "$1"',
               "sh", sql, capture=True).strip()


def database_counts(netbox, phpipam):
    return {
        "netbox": {
            table: int(pg_query(netbox, f"SELECT count(*) FROM {table}"))
            for table in ("ipam_prefix", "ipam_ipaddress", "ipam_vlan", "ipam_vrf")
        },
        "phpipam": {
            table: int(mysql_root(f"SELECT count(*) FROM `{phpipam}`.`{table}`"))
            for table in ("subnets", "ipaddresses", "vlans", "vrf")
        },
    }


def restore_netbox(path, name):
    print(f"Preparando NetBox em {name}...", flush=True)
    run("exec", "-T", "netbox-db", "createdb", "-U", "netbox", "-T", "template0", name)
    with open_dump(path) as source:
        header = source.read(512)
        source.seek(0)
        archive = header.startswith(b"PGDMP") or header[257:262] == b"ustar"
        if archive:
            command = ["pg_restore", "-U", "netbox", "-d", name, "--no-owner",
                       "--no-privileges", "--exit-on-error"]
            stream_to("netbox-db", command, file_chunks(source))
        else:
            command = ["psql", "-X", "-U", "netbox", "-d", name,
                       "-v", "ON_ERROR_STOP=1", "-q", "--single-transaction", "-f", "-"]
            stream_to("netbox-db", command, postgres_sql(source))
    count = pg_query(name, "SELECT count(*) FROM information_schema.tables "
                     "WHERE table_schema='public' AND table_name IN "
                     "('django_migrations','ipam_prefix','ipam_ipaddress');")
    if count != "3":
        raise RuntimeError("O backup restaurado não contém as tabelas esperadas do NetBox.")
    print("NetBox: estrutura validada.", flush=True)


def restore_phpipam(path, name):
    print(f"Preparando phpIPAM em {name}...", flush=True)
    importer = "imp_" + secrets.token_hex(8)
    password = secrets.token_hex(24)
    mysql_root(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; "
               f"CREATE USER '{importer}'@'localhost' IDENTIFIED BY '{password}'; "
               f"GRANT ALL PRIVILEGES ON `{name}`.* TO '{importer}'@'localhost';")
    try:
        with open_dump(path) as source:
            stream_to("phpipam-db", ["mariadb", "-u", importer, "--binary-mode", name],
                      mariadb_sql(source), options=("-e", f"MYSQL_PWD={password}"))
        count = mysql_root(f"SELECT COUNT(*) FROM information_schema.tables WHERE "
                           f"table_schema='{name}' AND table_name IN ('settings','subnets','ipaddresses','users');")
        if count != "4":
            raise RuntimeError("O backup restaurado não contém as tabelas esperadas do phpIPAM.")
        version = mysql_root(f"SELECT version FROM `{name}`.settings LIMIT 1;")
        if version not in ("1.83", "1.8.3"):
            raise RuntimeError(f"Backup phpIPAM versão {version!r}; o laboratório usa 1.8.3. "
                               "Atualize o banco para essa versão antes de ativá-lo.")
        mysql_root(f"GRANT ALL PRIVILEGES ON `{name}`.* TO 'phpipam'@'%';")
        print(f"phpIPAM: estrutura e versão {version} validadas.", flush=True)
    finally:
        mysql_root(f"DROP USER IF EXISTS '{importer}'@'localhost';")


def read_env():
    return dict(line.split("=", 1) for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
                if "=" in line and not line.lstrip().startswith("#"))


def free_redis_index(current):
    # The original cache uses index 1 while the original job queue uses 0.
    used = {current, 1 if current == 0 else current}
    for service in ("netbox-redis", "netbox-redis-cache"):
        info = run("exec", "-T", service, "sh", "-c",
                   'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli INFO keyspace', capture=True)
        used.update(int(index) for index in re.findall(r"^db(\d+):", info, re.M))
    for index in range(1, 16):
        if index not in used:
            return index
    raise RuntimeError("Nenhum índice Redis livre para uma restauração isolada.")


def write_env(original, changes):
    lines = []
    for line in original.splitlines():
        key = line.split("=", 1)[0]
        if key not in changes:
            lines.append(line)
    lines.extend(f"{key}={value}" for key, value in changes.items())
    temporary = ENV_FILE.with_name(".env.restore-tmp")
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(temporary, ENV_FILE)


def start_services(services):
    run("up", "-d", "--wait", "--wait-timeout", "300", *services)


def check_web(url):
    with urllib.request.urlopen(url, timeout=20) as response:
        if response.status != 200:
            raise RuntimeError(f"Interface indisponível: {url}")


def preserve_netbox_tokens(source, destination):
    # Keep secrets inside the database pipe. Only the owner username crosses databases.
    columns = 'id,created,expires,key,write_enabled,description,allowed_ips,last_used'
    export = ("COPY (SELECT t.id,t.created,t.expires,t.key,t.write_enabled,t.description,"
              "t.allowed_ips,t.last_used,u.username FROM users_token t "
              "JOIN users_user u ON u.id=t.user_id) TO STDOUT")
    prepare = ("BEGIN; CREATE TEMP TABLE incoming_tokens AS SELECT t.*,u.username "
               "FROM users_token t JOIN users_user u ON u.id=t.user_id WITH NO DATA")
    finish = f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM incoming_tokens t LEFT JOIN users_user u ON u.username=t.username
                     WHERE u.id IS NULL OR NOT u.is_active) THEN
            RAISE EXCEPTION 'Token owner missing or inactive';
          END IF;
        END $$;
        DELETE FROM users_token;
        INSERT INTO users_token ({columns},user_id)
        SELECT t.id,t.created,t.expires,t.key,t.write_enabled,t.description,t.allowed_ips,t.last_used,u.id
        FROM incoming_tokens t JOIN users_user u ON u.username=t.username;
        SELECT setval(pg_get_serial_sequence('users_token','id'),
                      GREATEST(COALESCE(max(id),1),1),count(*)>0) FROM users_token;
        COMMIT;
    """
    command = [*COMPOSE, 'exec', '-T', 'netbox-db', 'psql', '-X', '-q', '-U', 'netbox',
               '-v', 'ON_ERROR_STOP=1', '-d']
    with subprocess.Popen([*command, source, '-c', export], cwd=ROOT, env=DOCKER_ENV,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as reader:
        result = subprocess.run([*command, destination, '-c', prepare,
                                 '-c', f'COPY incoming_tokens ({columns},username) FROM STDIN',
                                 '-c', finish], cwd=ROOT, env=DOCKER_ENV, stdin=reader.stdout,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        reader.stdout.close()
        if reader.wait() or result.returncode:
            raise RuntimeError('Falha ao preservar tokens do NetBox. Confira os usuários ativos do snapshot.')
    count = pg_query(source, 'SELECT count(*) FROM users_token')
    if pg_query(destination, 'SELECT count(*) FROM users_token') != count:
        raise RuntimeError('A quantidade de tokens do NetBox diverge do banco original.')
    print(f'NetBox: {count} tokens preservados.', flush=True)


def preserve_phpipam_api(source, destination):
    # Both schemas are on the same MariaDB server. No API values leave the server.
    missing = mysql_root(f"""SELECT count(*) FROM `{source}`.users s
        LEFT JOIN `{destination}`.users d ON d.username=s.username
        WHERE s.token IS NOT NULL AND s.token<>'' AND d.id IS NULL""")
    if missing != '0':
        raise RuntimeError('Há tokens do phpIPAM vinculados a usuários ausentes do snapshot.')
    columns = ('id,app_id,app_code,app_permissions,app_comment,app_security,app_lock_type,'
               'app_lock_wait,app_nest_custom_fields,app_show_links,app_last_access')
    mysql_root(f"""START TRANSACTION;
        DELETE FROM `{destination}`.api;
        INSERT INTO `{destination}`.api ({columns}) SELECT {columns} FROM `{source}`.api;
        UPDATE `{destination}`.users d LEFT JOIN `{source}`.users s ON s.username=d.username
        SET d.token=s.token,d.token_valid_until=s.token_valid_until;
        COMMIT;""")
    count = mysql_root(f'SELECT count(*) FROM `{source}`.api')
    mismatch = mysql_root(f"""SELECT count(*) FROM `{source}`.api s
        LEFT JOIN `{destination}`.api d ON d.id=s.id
        WHERE d.id IS NULL OR NOT (BINARY s.app_code <=> BINARY d.app_code)
            OR NOT (s.app_id <=> d.app_id) OR NOT (s.app_permissions <=> d.app_permissions)
            OR NOT (s.app_security <=> d.app_security)""")
    if mismatch != '0' or mysql_root(f'SELECT count(*) FROM `{destination}`.api') != count:
        raise RuntimeError('As aplicações de API do phpIPAM divergem do banco original.')
    print(f'phpIPAM: {count} aplicações de API preservadas.', flush=True)


def preserve_api_access(changes):
    config = read_env()
    source_pg = config.get('NETBOX_ACTIVE_DATABASE', 'netbox')
    source_mysql = config.get('PHPIPAM_ACTIVE_DATABASE', 'phpipam')
    if any(not re.fullmatch(r'[A-Za-z0-9_]+', name) for name in (source_pg, source_mysql)):
        raise RuntimeError('Nome de banco ativo inválido.')
    preserve_netbox_tokens(source_pg, changes['NETBOX_ACTIVE_DATABASE'])
    preserve_phpipam_api(source_mysql, changes['PHPIPAM_ACTIVE_DATABASE'])


def activate(changes, services, stamp, preserve_access=False):
    original = ENV_FILE.read_text(encoding="utf-8-sig")
    backup = ENV_FILE.with_name(f".env.before-{stamp}")
    shutil.copy2(ENV_FILE, backup)
    print(f"Configuração anterior salva em {backup.name}.", flush=True)
    try:
        run("stop", *services)
        if preserve_access:
            preserve_api_access(changes)
        write_env(original, changes)
        start_services(services)
        if "netbox" in services:
            check_web("http://127.0.0.1:8010/login/")
        if "phpipam" in services:
            check_web("http://127.0.0.1:8011/index.php?page=login")
    except BaseException:
        print("Ativação falhou. Recuperando a configuração anterior...", flush=True)
        shutil.copy2(backup, ENV_FILE)
        # Recreate the stopped web containers with their previous database settings.
        start_services(services)
        raise
    print("Restauração ativa. Os bancos anteriores foram preservados.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--netbox", type=Path, help="pg_dump em SQL, formato custom/tar ou gzip")
    parser.add_argument("--phpipam", type=Path, help="mysqldump/mariadb-dump SQL ou gzip")
    parser.add_argument("--stage-only", action="store_true",
                        help="restaura e valida os bancos, sem trocar o ambiente ativo")
    parser.add_argument("--expected-manifest", type=Path,
                        help="confere a contagem de objetos de um snapshot antes da ativação")
    args = parser.parse_args()
    if not args.netbox and not args.phpipam:
        parser.error("Informe --netbox e/ou --phpipam.")
    if args.expected_manifest and not (args.netbox and args.phpipam):
        parser.error("A validação de snapshot exige os dois backups.")
    for path in (args.netbox, args.phpipam):
        if path is not None and (not path.is_file() or path.stat().st_size == 0):
            parser.error(f"Arquivo inexistente ou vazio: {path}")
    if not ENV_FILE.is_file():
        parser.error("Arquivo .env do laboratório não encontrado.")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(3)
    changes = {}
    services = []
    try:
        databases = []
        if args.netbox:
            databases.extend(("netbox-db", "netbox-redis", "netbox-redis-cache"))
        if args.phpipam:
            databases.append("phpipam-db")
        start_services(databases)
        if args.netbox:
            name = "netbox_" + stamp
            restore_netbox(args.netbox, name)
            changes["NETBOX_ACTIVE_DATABASE"] = name
            current = int(read_env().get("NETBOX_ACTIVE_REDIS_DB", "0"))
            changes["NETBOX_ACTIVE_REDIS_DB"] = str(free_redis_index(current))
            services.extend(("netbox-worker", "netbox"))
        if args.phpipam:
            name = "phpipam_" + stamp
            restore_phpipam(args.phpipam, name)
            changes["PHPIPAM_ACTIVE_DATABASE"] = name
            services.append("phpipam")
        if args.expected_manifest:
            manifest = json.loads(args.expected_manifest.read_text(encoding="utf-8"))
            actual = database_counts(changes["NETBOX_ACTIVE_DATABASE"], changes["PHPIPAM_ACTIVE_DATABASE"])
            if actual != manifest["counts"]:
                raise RuntimeError("As contagens dos bancos restaurados diferem do snapshot.")
            print("Contagens do snapshot conferidas nos dois bancos.", flush=True)
        if args.stage_only:
            if args.expected_manifest:
                preserve_api_access(changes)
            print("Bancos restaurados para validação:", changes)
        else:
            activate(changes, services, stamp, preserve_access=bool(args.expected_manifest))
    except subprocess.CalledProcessError as exc:
        print(f"Falha de comando Docker (código {exc.returncode}).", file=sys.stderr)
        print("Bancos de restauração parciais são mantidos para análise.", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        print(f"Falha: {exc}", file=sys.stderr)
        print("Bancos de restauração parciais são mantidos para análise.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
