from contextlib import ExitStack
from collections import Counter, defaultdict
import ipaddress
import os
from pathlib import Path
import secrets
import subprocess
import sys
from threading import Lock, Thread
from urllib.parse import urlsplit

from dotenv import dotenv_values
from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for

from migration import (AUTOMATIC_RULES, DEFAULT_AUTOMATIC_RULES, DNS_NAME_PATTERN, ENDPOINTS, SOURCE_TYPES, key,
                       TARGET_FIELDS, UPDATE_FIELDS, MigrationError, NetBox, PhpIPAM, apply_automatic_rules,
                       migrate, netbox_path, write_field_limits, duplicate_ip_groups, ip_link_details, IP_NONUNIQUE_ROLES, ref)

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
app.config["SESSION_COOKIE_SAMESITE"] = "Strict"
app.secret_key = secrets.token_hex(32)
jobs_lock = Lock()
jobs = {}
active_owner = None

CONFIG_FILE = Path(__file__).resolve().with_name(".env.migrator")
LAB_DIR = CONFIG_FILE.parent / "lab"
BASELINE = LAB_DIR / "snapshots" / "baseline"
SNAPSHOT_SCRIPT = LAB_DIR / "snapshot_lab.py"
CONFIG_FIELDS = {
    "php_url": "PHPIPAM_URL",
    "php_app": "PHPIPAM_APP_ID",
    "php_user": "PHPIPAM_USER",
    "php_password": "PHPIPAM_PASSWORD",
    "php_token": "PHPIPAM_TOKEN",
    "netbox_url": "NETBOX_URL",
    "netbox_token": "NETBOX_TOKEN",
}
SECRET_FIELDS = {"php_password", "php_token", "netbox_token"}


def baseline_available():
    return SNAPSHOT_SCRIPT.is_file() and all(
        (BASELINE / name).is_file() for name in ("manifest.json", "netbox.dump", "phpipam.sql.gz")
    )


def phpipam_tls_verify(config, url, verify):
    bundle = config.get("PHPIPAM_CA_BUNDLE")
    if not verify or urlsplit(url).scheme != "https" or not bundle:
        return verify
    path = Path(os.environ.get('IPAM_DOCKER_CA') or CONFIG_FILE.parent / bundle).resolve()
    if not path.is_file():
        raise MigrationError("O certificado PHPIPAM_CA_BUNDLE configurado no .env.migrator não foi encontrado.")
    return str(path)


def migration_report(rows, inventory, preview):
    by_kind = defaultdict(list)
    for row in rows:
        by_kind[row["kind"]].append(row)
    summary = []
    only_target_rows = []
    create_status = "Planejado" if preview else "Criado"
    link_status = "Vincular" if preview else "Vinculado"
    update_status = "Atualizar" if preview else "Atualizado"
    for kind in ENDPOINTS:
        items = by_kind[kind]
        statuses = Counter(row["status"] for row in items)
        current = inventory.get(kind, {"total": 0, "unmatched": []})
        matched = {item_id for row in items if row["status"] in ("Existente", "Associado") for item_id in row["existing_ids"]}
        selectable = sum(bool(row.get("selectable")) for row in items)
        only_target_rows.extend(current["unmatched"])
        summary.append(dict(kind=kind, source_type=SOURCE_TYPES[kind], source=len(items),
                            selectable=selectable, selected=selectable - statuses["Descartado"],
                            current=current["total"], matched=len(matched), create=statuses[create_status],
                            links=statuses[link_status],
                            updates=statuses[update_status], associated=statuses["Associado"],
                            reused=statuses["Reutilizado"], errors=statuses["Erro"], ignored=statuses["Ignorado"],
                            blocked=statuses["Bloqueado"], discarded=statuses["Descartado"],
                            unmatched=len(current["unmatched"]), projected=current["total"] + statuses[create_status]))
    totals = {key: sum(item[key] for item in summary) for key in
              ("source", "selectable", "selected", "current", "matched", "create", "links", "updates", "associated", "reused", "errors", "ignored", "blocked", "discarded", "unmatched", "projected")}
    customers = sorted((dict(id=row["customer_id"], name=row["source_label"]) for row in by_kind["Tenant"] if row.get("customer_id")),
                       key=lambda item: item["name"].casefold())
    issue_groups = {}
    for row in rows:
        if row["status"] in ("Erro", "Bloqueado") and row.get("issue"):
            issue = row["issue"]
            group = issue_groups.setdefault(issue["code"], dict(code=issue["code"], title=issue["title"], count=0))
            group["count"] += 1
    impacts, roots = dependency_impact(rows)
    mask_conflicts = source_mask_conflicts(rows)
    return dict(summary=summary, totals=totals, rows=rows + only_target_rows, customers=customers,
                impacts=impacts, roots=roots,
                mask_conflicts=mask_conflicts, review=build_review(rows, roots, mask_conflicts, totals),
                issues=sorted(issue_groups.values(), key=lambda item: -item["count"]),
                endpoints={kind: netbox_path(endpoint) for kind, endpoint in ENDPOINTS.items()})


def dependency_impact(rows):
    index = {row["row_id"]: row for row in rows}
    children = defaultdict(set)
    caused = defaultdict(set)
    roots = Counter()
    for row in rows:
        for dependency in row.get("dependencies", []):
            if dependency["row_id"] in index:
                children[dependency["row_id"]].add(row["row_id"])
        if row["status"] not in ("Erro", "Bloqueado") or not row.get("issue"):
            continue
        current = row
        visited = {row["row_id"]}
        while current.get("issue"):
            dependency = current["issue"].get("dependency")
            if dependency not in index or dependency in visited:
                break
            visited.add(dependency)
            caused[dependency].add(row["row_id"])
            current = index[dependency]
        row["root_cause"] = current["row_id"]
        roots[current["row_id"]] += 1
    impacts = {}
    for row_id in children.keys() | caused.keys():
        descendants = set()
        pending = list(children[row_id])
        while pending:
            child = pending.pop()
            if child == row_id or child in descendants:
                continue
            descendants.add(child)
            pending.extend(children[child])
        related = descendants | caused[row_id]
        affected = caused[row_id]
        related_counts = Counter(index[item]["kind"] for item in related)
        affected_counts = Counter(index[item]["kind"] for item in affected)
        impacts[row_id] = dict(related=sorted(related), caused=sorted(affected),
                               groups=[dict(kind=kind, related=related_counts[kind], caused=affected_counts[kind])
                                       for kind in ENDPOINTS if related_counts[kind] or affected_counts[kind]])
    root_rows = [dict(row_id=row_id, kind=index[row_id]["kind"], label=index[row_id]["source_label"],
                      title=(index[row_id].get("issue") or {}).get("title", "Objeto descartado" if index[row_id]["status"] == "Descartado" else "Dependência"),
                      count=count, dependent_count=len(caused[row_id]))
                 for row_id, count in roots.most_common()]
    return impacts, root_rows


def source_mask_conflicts(rows):
    by_address = defaultdict(list)
    for row in rows:
        if row["kind"] != "Endereço IP":
            continue
        fields = row["source_fields"]
        dependencies = {item["kind"]: item["source_id"] for item in row["dependencies"]}
        try:
            address = ipaddress.ip_address(fields["IP"])
            network = ipaddress.ip_network(fields["Prefixo pai"], strict=False)
        except (ValueError, KeyError):
            continue
        subnet_id = dependencies.get("Prefixo")
        if not subnet_id or address not in network:
            continue
        by_address[(str(address), dependencies.get("VRF"))].append({
            "row_id": row["row_id"], "subnet_id": subnet_id, "prefix": str(network),
            "mask": network.prefixlen, "vrf": fields.get("VRF", "Global"),
        })
    groups = {}
    for (address, vrf_id), variants in by_address.items():
        if len({variant["mask"] for variant in variants}) < 2:
            continue
        options = {variant["subnet_id"]: {key: variant[key] for key in ("subnet_id", "prefix", "mask")}
                   for variant in variants}
        group_id = "mask:" + str(vrf_id or "global") + ":" + ",".join(sorted(options))
        group = groups.setdefault(group_id, dict(id=group_id, vrf=variants[0]["vrf"],
                                                   options=sorted(options.values(), key=lambda item: (item["mask"], item["prefix"])),
                                                   addresses=[]))
        group["addresses"].append(dict(address=address, variants=variants))
    return sorted(groups.values(), key=lambda group: (-len(group["addresses"]), group["id"]))


def build_review(rows, roots, mask_conflicts, totals):
    index = {row['row_id']: row for row in rows}
    order = {kind: position for position, kind in enumerate(ENDPOINTS)}
    queue = []
    grouped = set()
    for group in mask_conflicts:
        unresolved = [address for address in group['addresses'] if len({
            variant['mask'] for variant in address['variants']
            if index[variant['row_id']]['status'] != 'Descartado'
        }) > 1]
        if not unresolved:
            continue
        for address in unresolved:
            for variant in address['variants']:
                row = index[variant['row_id']]
                if row.get('conflict_field') == 'address' and any(
                    candidate.get('source_row') for candidate in row.get('candidates', [])
                ):
                    grouped.add(row['row_id'])
        queue.append(dict(id=group['id'], mask_id=group['id'], kind='Endereço IP',
                          label=' / '.join(option['prefix'] for option in group['options']),
                          title='IPs repetidos com máscaras diferentes', count=len(unresolved),
                          hint='Confirme qual sub-rede representa os IPs duplicados. A escolha descarta somente as cópias da outra sub-rede.'))
    for root in roots:
        if root['row_id'] in grouped:
            continue
        row = index[root['row_id']]
        issue = row.get('issue') or {}
        hint = issue.get('hint') or 'Revise a seleção da dependência ou descarte os registros que precisam dela.'
        if row.get('field_correction'):
            hint = 'Abra o problema para ajustar o valor destinado ao NetBox. A correção será salva somente no plano e os dependentes serão recalculados.'
        elif issue.get('code') == 'dependency' and issue.get('dependency') not in index:
            hint = 'A referência indicada não está presente na origem. Corrija o vínculo no phpIPAM e simule novamente. Se o registro for residual, descarte-o do plano.'
        if row.get('candidates'):
            field = row.get('conflict_field')
            if row['kind'] == 'Tenant' and field == 'name':
                hint = 'Confirme se os nomes representam o mesmo cliente. Associe ao Tenant existente ou atualize somente o nome, se o cadastro do phpIPAM for o correto.'
            elif row['kind'] == 'Prefixo' and field == 'vlan':
                hint = 'Compare o grupo e o VID das VLANs. Se a VLAN da origem estiver correta, atualize o vínculo VLAN do prefixo existente; caso contrário, associe ao prefixo mantendo sua VLAN atual.'
            elif row['kind'] == 'Endereço IP' and field == 'address':
                hint = 'Confira a sub-rede pai, a VRF e a máscara configurada no equipamento. Atualize o campo Endereço se a máscara da origem for correta ou associe mantendo a máscara atual do NetBox.'
            elif issue.get('code') == 'ambiguous':
                hint = 'Compare os IDs, Tenant, DNS e descrições dos candidatos. Escolha explicitamente o registro que corresponde ao objeto de origem.'
            elif row['kind'] == 'VLAN' and field == 'name':
                hint = 'Confira se o mesmo VID dentro do grupo representa a mesma VLAN. Se confirmado, associe ao registro correspondente. Se forem redes diferentes, corrija o grupo ou VID no phpIPAM e simule novamente.'
        queue.append(dict(**root, id=root['row_id'], hint=hint,
                          message=issue.get('message', row.get('detail', ''))))
    queue.sort(key=lambda item: (order[item['kind']], not bool(item.get('mask_id')), -item['count'], item['id']))
    return dict(queue=queue, ready=not queue and not totals['errors'] and not totals['blocked'])


def reviewed_actions(report):
    return {row['row_id']: {key: row.get(key) for key in
            ('status', 'target_id', 'target_fields', 'actual_fields', 'update_changes', 'resolved_candidate', 'dependencies')}
            for row in report['rows'] if row.get('selectable') and row['status'] != 'Descartado'}


def browser_owner():
    return session.setdefault("operation_owner", secrets.token_urlsafe(24))


def operation_state(owner):
    with jobs_lock:
        own = jobs.get(owner)
        active = jobs.get(active_owner)
        return (dict(own) if own else None,
                dict(running=active is not None,
                     progress=active.get("progress") if active and active_owner == owner else None,
                     message=(active["message"] if active_owner == owner else "Outra operação está em andamento.") if active else ""))


def connection_values(config, previous, submitted=False):
    defaults = {field: config.get(key) or "" for field, key in CONFIG_FIELDS.items()}
    old_values = previous["values"] if previous else {}
    old_defaults = previous["defaults"] if previous else defaults
    defaults["verify"] = str(config.get("VERIFY_TLS") or "true").lower() in ("true", "1", "yes", "on")
    values = {}
    for field, default in defaults.items():
        if field in SECRET_FIELDS:
            values[field] = ""
        elif field == "verify":
            values[field] = request.form.get("verify") == "on" if submitted else (old_values.get(field, default) if old_defaults.get(field) == default else default)
        else:
            retained = old_values.get(field, default) if old_defaults.get(field) == default else default
            values[field] = request.form.get(field, retained).strip() if submitted else retained
    manual = {}
    credentials = {}
    for field in SECRET_FIELDS:
        keys = ("netbox_url",) if field == "netbox_token" else ("php_url", "php_app", "php_user")
        same_connection = previous and all(old_values.get(key) == values[key] for key in keys)
        retained = previous["manual"].get(field, "") if same_connection else ""
        supplied = request.form.get(field, "") if submitted else ""
        if field != "php_password":
            supplied = supplied.strip()
        manual[field] = supplied or retained
        credentials[field] = manual[field] or defaults[field]
    return values, manual, credentials, defaults


def run_operation(job, config):
    global active_owner
    report = None
    error = None
    message = ""
    snapshot = None

    def progress(text, counts=None):
        with jobs_lock:
            job["message"] = text
            job["progress"] = counts

    try:
        if job["action"] == "restore":
            subprocess.run([sys.executable, str(SNAPSHOT_SCRIPT), "restore", "--name", "baseline"],
                           cwd=LAB_DIR, check=True)
            message = "Snapshot restaurado. Os tokens do NetBox e as aplicações de API do phpIPAM foram preservados."
        else:
            values, credentials = job["values"], job["credentials"]
            with ExitStack() as stack:
                progress("Conectando ao phpIPAM e ao NetBox…")
                source_verify = phpipam_tls_verify(config, values["php_url"], values["verify"])
                source = PhpIPAM(values["php_url"], values["php_app"], credentials["php_token"],
                                 values["php_user"], credentials["php_password"], source_verify)
                stack.callback(source.close)
                target = NetBox(values["netbox_url"], credentials["netbox_token"], values["verify"])
                stack.callback(target.close)
                inventory = {}
                preview = job["action"] == "preview"
                snapshot = {}
                if not preview:
                    progress('Revalidando o plano com os dados atuais das duas APIs…')
                    checked_rows, _ = migrate(source, target, inventory=inventory, progress=progress,
                                              snapshot=snapshot, excluded=job['excluded'], resolutions=job['resolutions'],
                                              record_progress=progress)
                    checked = migration_report(checked_rows, inventory, True)
                    if not checked['review']['ready'] or reviewed_actions(checked) != job['reviewed_actions']:
                        raise MigrationError('Os dados das APIs mudaram desde a revisão. Faça uma nova simulação e revise as alterações antes de importar.')
                    inventory = {}
                rows, _ = migrate(source, target, dry_run=preview, inventory=inventory, progress=progress,
                                  snapshot=snapshot, excluded=job["excluded"], allowed=job["allowed"],
                                  resolutions=job["resolutions"], approved_updates=job["approved_updates"],
                                  record_progress=progress)
                automatic_summary = {}
                if preview and job['automatic_rules']:
                    progress('Aplicando regras de correção e recalculando dependências…')
                    rows, inventory, decisions, automatic_summary = apply_automatic_rules(
                        snapshot, job['excluded'], job['resolutions'], job['automatic_rules'], rows, inventory)
                    job['resolutions'] = decisions
                report = migration_report(rows, inventory, preview)
                report['automatic'] = automatic_summary
    except MigrationError as exc:
        error = str(exc)
    except Exception:
        app.logger.exception("Falha na operação %s", job["action"])
        error = "Falha durante a operação. Consulte o terminal do Flask para os detalhes."
    finally:
        with jobs_lock:
            job.update(status="failed" if error else "completed", report=report, error=error, message=message,
                       snapshot=snapshot if report else None)
            if report:
                job["excluded"] = {row["row_id"] for row in report["rows"] if row["status"] == "Descartado"}
                source_ids = {row["row_id"] for row in report["rows"] if row.get("selectable")}
                job["resolutions"] = {row_id: resolution for row_id, resolution in job["resolutions"].items() if row_id in source_ids}
            active_owner = None


def launch_operation(owner, action, config, values, manual, credentials, defaults):
    global active_owner
    request_id = request.form.get("request_id") or secrets.token_urlsafe(24)
    with jobs_lock:
        previous = jobs.get(owner)
        # A segunda requisição da mesma página acompanha o trabalho já iniciado.
        if active_owner is not None or (previous and previous["request_id"] == request_id):
            return
        if action == "execute" and not (previous and previous["action"] == "preview"
                and previous["status"] == "completed" and previous["report"] is not None
                and previous["values"] == values and previous["credentials"] == credentials
                and request.form.get("plan_id") == previous["request_id"]
                and request.form.get("selection_revision") == str(previous["selection_revision"])):
            flash("Faça uma nova simulação com as configurações atuais antes de iniciar a migração.", "error")
            return
        if action == "execute" and not any(previous["report"]["totals"][field] for field in ("create", "links", "updates")):
            flash("Não há criações, vínculos ou atualizações selecionados para executar.", "error")
            return
        if action == 'execute' and not previous['report']['review']['ready']:
            flash('Resolva ou descarte os problemas pendentes antes de iniciar a migração.', 'error')
            return
        same_source = (previous and previous["action"] in ("preview", "execute")
                       and all(previous["values"][field] == values[field] for field in ("php_url", "php_app", "netbox_url")))
        excluded = set(previous.get("excluded", ())) if same_source and action != "restore" else set()
        resolutions = dict(previous.get("resolutions", {})) if same_source and action != "restore" else {}
        automatic_rules = ([rule for rule in AUTOMATIC_RULES if rule in request.form.getlist('automatic_rules')]
                           if action == 'preview' else list(previous.get('automatic_rules', ())) if previous else [])
        allowed = ({row["row_id"]: row["status"] for row in previous["report"]["rows"]
                    if row["selectable"] and row["status"] in ("Planejado", "Vincular", "Atualizar")}
                   if action == "execute" else None)
        approved_updates = ({row["row_id"]: dict(target_id=row["target_id"], changes=row["update_changes"])
                             for row in previous["report"]["rows"] if row["status"] == "Atualizar"}
                            if action == "execute" else {})
        job = dict(request_id=request_id, action=action, status="running", report=None, error=None,
                   message="Restaurando os bancos do laboratório…" if action == "restore" else "Iniciando a operação…",
                   values=values, manual=manual, credentials=credentials, defaults=defaults,
                   excluded=excluded, allowed=allowed, resolutions=resolutions, approved_updates=approved_updates,
                   automatic_rules=automatic_rules, automatic_exempt=set(),
                   reviewed_actions=reviewed_actions(previous['report']) if action == 'execute' else {},
                   selection_revision=0, snapshot=None)
        jobs[owner] = job
        active_owner = owner
    try:
        Thread(target=run_operation, args=(job, config), daemon=True).start()
    except RuntimeError:
        with jobs_lock:
            job.update(status="failed", error="Não foi possível iniciar a operação.")
            active_owner = None


@app.get("/operation-status")
def operation_status():
    _, state = operation_state(browser_owner())
    response = jsonify(state)
    response.headers["Cache-Control"] = "no-store"
    return response


def duplicate_inventory(target, snapshot, current):
    vrfs = {ref(obj['id']): obj for obj in snapshot['targets']['vrfs']}
    inventory = []
    for (vrf_id, address), members in duplicate_ip_groups(current).items():
        vrf = vrfs.get(vrf_id, {})
        unique = vrf.get('enforce_unique', True)
        roles = [obj.get('role') for obj in members]
        allow_update = not unique or all((role.get('value') if isinstance(role, dict) else role)
                                         in IP_NONUNIQUE_ROLES for role in roles)
        records = []
        for obj in members:
            try:
                binding = target.ip_binding(obj)
            except MigrationError:
                binding = 'Vínculo não verificado'
            records.append(dict(id=obj['id'], address=obj['address'], description=obj.get('description'),
                                dns=obj.get('dns_name'), binding=binding, **ip_link_details(obj),
                                can_delete=binding == 'Sem vínculo',
                                can_delete_linked=binding in ('Interface', 'Gerenciamento OOB'),
                                can_unlink=binding == 'Interface' and allow_update))
        inventory.append(dict(address=address, vrf=vrf.get('name', 'Global'), records=records))
    return inventory


@app.post('/duplicate-ips')
def duplicate_ips():
    global active_owner
    data = request.get_json(silent=True)
    csrf = session.get('restore_csrf')
    if not isinstance(data, dict) or not csrf or not isinstance(data.get('csrf'), str) or not secrets.compare_digest(csrf.encode(), data['csrf'].encode()):
        abort(403)
    owner = browser_owner()
    action = data.get('action')
    ids = data.get('ids', [])
    if action not in ('inspect', 'delete', 'delete_linked', 'unlink') or not isinstance(ids, list) or any(type(i) is not int or i < 1 for i in ids):
        return jsonify(error='Solicitação inválida.'), 400
    if action != 'inspect':
        prefix = {'delete':'EXCLUIR ', 'delete_linked':'EXCLUIR VINCULADO ', 'unlink':'DESVINCULAR '}[action]
        phrase = prefix + ','.join(map(str, sorted(set(ids))))
        if not ids or data.get('confirm') != phrase or (action == 'unlink' and len(ids) != 1):
            return jsonify(error='Confirme os IDs da operação.'), 400
    with jobs_lock:
        job = jobs.get(owner)
        if (active_owner is not None or not job or job['action'] != 'preview' or job['status'] != 'completed'
                or data.get('plan_id') != job['request_id'] or data.get('revision') != job['selection_revision']):
            return jsonify(error='O plano mudou. Recarregue a página.'), 409
        snapshot = job['snapshot']
        original = {obj['id']: obj for obj in snapshot['targets']['ip-addresses']}
        groups = duplicate_ip_groups(original.values())
        selected = set(ids)
        if not selected.issubset({obj['id'] for members in groups.values() for obj in members}):
            return jsonify(error='Selecione apenas duplicados do inventário revisado.'), 400
        if any(all(obj['id'] in selected for obj in members) for members in groups.values()):
            return jsonify(error='Mantenha pelo menos um registro por IP e VRF.'), 400
        active_owner = owner
        job['message'] = 'Verificando vínculos de IP no NetBox…'
    changed = []
    attempted = False
    error = None
    try:
        values = job['values']
        with ExitStack() as stack:
            target = NetBox(values['netbox_url'], job['credentials']['netbox_token'], values['verify'])
            stack.callback(target.close)
            current = {obj['id']: obj for obj in target.records('ip-addresses')}
            fresh_groups = duplicate_ip_groups(current.values())
            if action == 'inspect':
                return jsonify(groups=duplicate_inventory(target, snapshot, current.values()))
            for i in selected:
                group = key('Endereço IP', original[i])
                if (fresh_groups.get(group) is None or
                        {obj['id']: obj for obj in fresh_groups[group]} != {obj['id']: obj for obj in groups[group]}):
                    raise MigrationError('Os registros mudaram no NetBox. Faça uma nova simulação.')
            if action == 'delete':
                for i in selected:
                    target.check_ip_removal(current[i])
            elif action == 'delete_linked':
                expected = data.get('bindings')
                if not isinstance(expected, dict) or set(expected) != {str(i) for i in selected}:
                    raise MigrationError('Confirme os vínculos de cada IP selecionado.')
                for i in sorted(selected):
                    obj = current[i]
                    link = ip_link_details(obj)
                    binding = target.ip_binding(obj)
                    if (binding not in ('Interface', 'Gerenciamento OOB') or
                            expected[str(i)] != {'binding':binding, 'device_id':link['device_id'], 'interface_id':link['interface_id']}):
                        raise MigrationError(f'IP #{i} protegido ou com vínculo alterado. Consulte novamente o inventário.')
            else:
                members = fresh_groups[key('Endereço IP', current[ids[0]])]
                records = duplicate_inventory(target, snapshot, members)[0]['records']
                if not any(item['id'] == ids[0] and item['can_unlink'] for item in records):
                    raise MigrationError('A desvinculação está bloqueada pelo vínculo ou pela unicidade do IP.')
            for i in sorted(selected):
                attempted = True
                if action in ('delete', 'delete_linked'):
                    target.delete_ip(i)
                    del current[i]
                else:
                    updated = target.update('ip-addresses', i, {'assigned_object_type': None, 'assigned_object_id': None})
                    if updated.get('id') != i or updated.get('assigned_object_id') or updated.get('assigned_object_type'):
                        raise MigrationError('O NetBox não confirmou a desvinculação.')
                    current[i] = updated
                changed.append(i)
    except MigrationError as exc:
        error = str(exc)
    except Exception:
        app.logger.exception('Falha na revisão de IPs duplicados')
        error = 'Falha ao verificar ou modificar os IPs.'
    finally:
        with jobs_lock:
            active_owner = None
            job['message'] = ''
            if attempted:
                job['selection_revision'] += 1
                job['status'] = 'failed'
                job['error'] = f'Alterações confirmadas: {changed}. {error or ""} Faça uma nova simulação.'
                if action in ('delete', 'delete_linked'):
                    job['resolutions'] = {k:v for k,v in job['resolutions'].items()
                                          if v.get('candidate') not in {f'netbox:{i}' for i in changed}
                                          or not k.startswith('addresses:')}
                if not error:
                    try:
                        snapshot['targets']['ip-addresses'] = list(current.values())
                        inventory = {}
                        rows, _ = migrate(None, None, snapshot=snapshot, inventory=inventory,
                                          excluded=job['excluded'], resolutions=job['resolutions'])
                        job['report'] = migration_report(rows, inventory, True)
                        job['error'] = None
                        job['status'] = 'completed'
                        verb = 'Desvinculados' if action == 'unlink' else 'Excluídos'
                        flash(verb + ' no NetBox os IDs ' + ', '.join(map(str, changed)) + '. Plano atualizado.', 'success')
                    except Exception:
                        app.logger.exception('Falha ao recalcular plano após alteração')
    return jsonify(changed=changed, error=error, reload=attempted), 409 if error else 200


@app.post("/selection")
def update_selection():
    payload = request.get_json(silent=True)
    csrf = session.get("restore_csrf")
    if not isinstance(payload, dict) or not csrf or not isinstance(payload.get("csrf"), str) or not secrets.compare_digest(csrf.encode(), payload["csrf"].encode()):
        abort(403)
    owner = browser_owner()
    with jobs_lock:
        job = jobs.get(owner)
        if (active_owner is not None or not job or job["status"] != "completed" or job["action"] != "preview"
                or payload.get("plan_id") != job["request_id"] or payload.get("revision") != job["selection_revision"]):
            return jsonify(error="O plano mudou. Recarregue a página para recuperar a seleção atual."), 409
        excluded = payload.get("excluded")
        allowed = {row["row_id"] for row in job["report"]["rows"] if row.get("selectable")}
        if not isinstance(excluded, list) or len(excluded) > len(allowed) or any(not isinstance(value, str) or value not in allowed for value in excluded):
            return jsonify(error="A seleção contém objetos inválidos."), 400
        excluded = set(excluded)
        resolutions = payload.get("resolutions", job["resolutions"])
        automatic_rules = payload.get('automatic_rules')
        if automatic_rules is not None and (not isinstance(automatic_rules, list)
                or any(not isinstance(rule, str) or rule not in AUTOMATIC_RULES for rule in automatic_rules)):
            return jsonify(error='Regras automáticas inválidas.'), 400
        importing = payload.get('import_decisions') is True
        current_rows = {row["row_id"]: row for row in job["report"]["rows"]}
        if not isinstance(resolutions, dict) or len(resolutions) > len(allowed):
            return jsonify(error="As resoluções do plano são inválidas."), 400
        for row_id, resolution in resolutions.items():
            if row_id not in allowed or not isinstance(resolution, dict):
                return jsonify(error="A resolução contém um objeto inválido."), 400
            if resolution == job["resolutions"].get(row_id):
                continue
            corrections = resolution.get('corrections', {})
            old_corrections = job['resolutions'].get(row_id, {}).get('corrections', {})
            correction = current_rows[row_id].get('field_correction') or {}
            kind = current_rows[row_id]['kind']
            if not isinstance(corrections, dict):
                return jsonify(error='Correção de campo inválida.'), 400
            for field, value in corrections.items():
                if field in old_corrections and value == old_corrections[field]:
                    continue
                limit = write_field_limits(kind).get(field) if importing and field in TARGET_FIELDS[kind] else correction.get('limit') if field == correction.get('field') else None
                if (limit is None or not isinstance(value, str)
                        or len(value) > limit or (not value.strip() and field in ('name', 'slug'))):
                    return jsonify(error='Informe um valor válido dentro do limite indicado.'), 400
                if field == 'dns_name' and value.strip() and not DNS_NAME_PATTERN.fullmatch(value.strip()):
                    return jsonify(error='DNS inválido. Use um nome compatível ou deixe o campo vazio.'), 400
            if resolution.get('action') == 'correct' and corrections:
                continue
            if resolution.get("action") not in ("reuse", "update") or not isinstance(resolution.get("candidate"), str):
                return jsonify(error="Escolha uma associação ou atualização válida."), 400
            if importing:
                fields = resolution.get('fields', [])
                candidate_id = resolution['candidate']
                if (not isinstance(fields, list) or any(not isinstance(field, str) for field in fields)
                        or not set(fields).issubset(UPDATE_FIELDS[kind])
                        or (resolution['action'] == 'update' and not fields) or (resolution['action'] == 'reuse' and fields)
                        or not ((candidate_id.startswith('netbox:') and candidate_id[7:].isdigit())
                                or (candidate_id.startswith('source:') and candidate_id[7:] in allowed))):
                    return jsonify(error='O arquivo contém uma correspondência ou atualização inválida.'), 400
                continue
            candidate = next((candidate for candidate in current_rows[row_id]["candidates"]
                              if candidate["key"] == resolution["candidate"]), None)
            if candidate is None:
                return jsonify(error="O candidato não pertence às correspondências deste registro."), 400
            fields = resolution.get("fields", [])
            if not isinstance(fields, list) or any(not isinstance(field, str) for field in fields):
                return jsonify(error="Os campos da atualização são inválidos."), 400
            if resolution["action"] == "update" and (not candidate["can_update"] or not fields
                    or not set(fields).issubset({change["field"] for change in candidate["differences"]})):
                return jsonify(error="Selecione campos divergentes de um objeto existente para atualizar."), 400
            if resolution["action"] == "reuse" and fields:
                return jsonify(error="A associação não possui campos de atualização."), 400
        try:
            inventory = {}
            rows, _ = migrate(None, None, dry_run=True, inventory=inventory, snapshot=job["snapshot"],
                              excluded=excluded, resolutions=resolutions)
            automatic_summary = job['report'].get('automatic', {})
            exempt = set(job.get('automatic_exempt', ()))
            rules_to_apply = automatic_rules if automatic_rules is not None else job.get('automatic_rules', [])
            if automatic_rules is not None:
                exempt.clear()
            else:
                exempt.update(row_id for row_id in job['resolutions'].keys() | resolutions.keys()
                              if job['resolutions'].get(row_id) != resolutions.get(row_id))
            if rules_to_apply:
                rows, inventory, resolutions, automatic_summary = apply_automatic_rules(
                    job['snapshot'], excluded, resolutions, rules_to_apply, rows, inventory, exempt)
            report = migration_report(rows, inventory, True)
            report['automatic'] = automatic_summary
        except Exception:
            app.logger.exception("Falha ao recalcular a seleção")
            return jsonify(error="Não foi possível recalcular a seleção. O plano anterior foi preservado."), 500
        previous_rows = {row["row_id"]: row for row in job["report"]["rows"]}
        current_rows = {row["row_id"]: row for row in report["rows"]}
        changes = [row for row_id, row in current_rows.items() if previous_rows.get(row_id) != row]
        removed = list(previous_rows.keys() - current_rows.keys())
        job.update(report=report, excluded=excluded, resolutions=resolutions, selection_revision=job["selection_revision"] + 1)
        job['automatic_exempt'] = exempt
        if automatic_rules is not None:
            job['automatic_rules'] = automatic_rules
        response = jsonify(summary=report["summary"], totals=report["totals"], issues=report["issues"], changes=changes,
                           impacts=report["impacts"], roots=report["roots"], mask_conflicts=report["mask_conflicts"], review=report['review'], removed=removed,
                           excluded=sorted(excluded), resolutions=resolutions, revision=job["selection_revision"], automatic=automatic_summary)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/restore-lab")
def restore_lab():
    csrf = session.get("restore_csrf")
    if not csrf or not secrets.compare_digest(csrf.encode(), request.form.get("csrf", "").encode()):
        abort(403)
    if request.form.get("confirmed") != "yes":
        abort(400)
    if not baseline_available():
        flash("O snapshot baseline do laboratório não está disponível.", "error")
    else:
        owner = browser_owner()
        previous, _ = operation_state(owner)
        config = dotenv_values(CONFIG_FILE, encoding="utf-8-sig", interpolate=False)
        values, manual, credentials, defaults = connection_values(config, previous)
        launch_operation(owner, "restore", config, values, manual, credentials, defaults)
    return redirect(url_for("index"), code=303)


@app.route("/", methods=["GET", "POST"])
def index():
    owner = browser_owner()
    previous, state = operation_state(owner)
    config = dotenv_values(CONFIG_FILE, encoding="utf-8-sig", interpolate=False)
    values, manual, credentials, defaults = connection_values(config, previous, request.method == "POST")
    if request.method == "POST":
        action = request.form.get("action")
        if action not in ("preview", "execute"):
            abort(400)
        launch_operation(owner, action, config, values, manual, credentials, defaults)
        return redirect(url_for("index"), code=303)

    configured = {field: bool(credentials[field]) for field in SECRET_FIELDS}
    completed = previous and previous["status"] == "completed"
    report = previous["report"] if completed and not state["running"] else None
    mode = previous["action"] if report is not None else None
    can_execute = (mode == "preview" and previous["values"] == values
                   and previous["credentials"] == credentials)
    error = previous["error"] if previous and not state["running"] else None
    restore_message = previous["message"] if completed and previous["action"] == "restore" and not state["running"] else None
    restore_csrf = session.setdefault("restore_csrf", secrets.token_urlsafe(32))
    response = app.make_response(render_template("index.html", values=values, configured=configured,
                                                error=error, mode=mode, report=report, operation=state,
                                                can_execute=can_execute,
                                                plan_id=previous["request_id"] if mode == "preview" else "",
                                                selection_revision=previous["selection_revision"] if mode == "preview" else 0,
                                                excluded=sorted(previous["excluded"]) if mode == "preview" else [],
                                                resolutions=previous["resolutions"] if mode == "preview" else {},
                                                automatic_rules=AUTOMATIC_RULES,
                                                duplicate_delete_url=url_for('duplicate_ips'),
                                                selected_automatic_rules=previous.get('automatic_rules', DEFAULT_AUTOMATIC_RULES) if previous else DEFAULT_AUTOMATIC_RULES,
                                                request_id=secrets.token_urlsafe(24), restore_message=restore_message,
                                                restore_csrf=restore_csrf, baseline_available=baseline_available()))
    response.headers["Cache-Control"] = "no-store"
    return response


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, load_dotenv=False)
