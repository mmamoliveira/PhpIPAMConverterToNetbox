import ipaddress
import re
import unicodedata
from collections import Counter, defaultdict
from urllib.parse import quote, urlsplit

import requests


class MigrationError(Exception):
    def __init__(self, message, code="migration", dependency=None):
        super().__init__(message)
        self.code = code
        self.dependency = dependency


def base_url(value):
    value = value.strip().rstrip("/")
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise MigrationError("Informe uma URL HTTP ou HTTPS válida, sem credenciais.")
    return value


def ref(value):
    if isinstance(value, dict):
        value = value.get("id")
    return str(value) if value not in (None, "", 0, "0") else None


def flag(value):
    return str(value).lower() in ("1", "true")


def clean(value):
    return str(value or "").strip()


def slug(value):
    return re.sub(r"[^a-z0-9_-]+", "-", value.lower()).strip("-")[:100]


class API:
    def __init__(self, url, verify=True):
        self.url = base_url(url)
        self.session = requests.Session()
        self.session.verify = verify
        self.session.headers["Accept"] = "application/json"

    def close(self):
        self.session.close()

    def request(self, method, path, *, empty=False, **kwargs):
        url = path if path.startswith(("http://", "https://")) else self.url + "/" + path.lstrip("/")
        if urlsplit(url)[:2] != urlsplit(self.url)[:2]:
            raise MigrationError("A API retornou um endereço de paginação externo.")
        try:
            response = self.session.request(method, url, timeout=(10, 60), allow_redirects=False, **kwargs)
        except requests.RequestException as exc:
            raise MigrationError(f"Falha de conexão com {urlsplit(self.url).netloc}: {type(exc).__name__}") from exc
        if method == 'DELETE' and response.status_code == 204:
            return None
        try:
            data = response.json()
        except ValueError:
            raise MigrationError(f"{method} {urlsplit(url).path}: resposta inválida (HTTP {response.status_code}).")
        if empty and response.status_code == 404 and isinstance(data, dict):
            message = clean(data.get("message")).lower()
            if "no " in message and ("found" in message or "available" in message or "exist" in message or "configured" in message):
                return {"data": []}
        if not response.ok or response.is_redirect or (isinstance(data, dict) and data.get("success") is False):
            detail = data.get("message", data) if isinstance(data, dict) else data
            raise MigrationError(f"{method} {urlsplit(url).path} (HTTP {response.status_code}): {str(detail)[:500]}")
        return data


class PhpIPAM(API):
    def __init__(self, url, app_id, token, username, password, verify=True):
        root = base_url(url)
        if not app_id:
            raise MigrationError("Informe o App ID do phpIPAM.")
        super().__init__(root + "/api/" + quote(app_id, safe=""), verify)
        try:
            if not token:
                if not username or not password:
                    raise MigrationError("Informe o token ou usuário e senha do phpIPAM.")
                data = self.request("POST", "user/", auth=(username, password))
                token = data.get("data", {}).get("token")
                if not token:
                    raise MigrationError("O phpIPAM não retornou um token.")
            self.session.headers["token"] = token
        except Exception:
            self.close()
            raise

    def records(self, path):
        body = self.request("GET", path, empty=True)
        data = body.get("data")
        if data in (None, [], {}):
            return []
        if isinstance(data, dict) and all(isinstance(item, dict) for item in data.values()):
            data = list(data.values())
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise MigrationError(f"Formato inesperado no phpIPAM: {path}")
        return data

    def snapshot(self, progress=None):
        if progress:
            progress("Consultando customers, seções, VRFs, domínios L2, VLANs e sub-redes do phpIPAM…")
        data = {name: self.records(path) for name, path in {
            "customers": "tools/customers/", "sections": "sections/", "domains": "l2domains/", "vrfs": "vrf/",
            "vlans": "vlan/", "subnets": "subnets/", "tags": "addresses/tags/",
        }.items()}
        for vlan in data["vlans"]:
            if "id" not in vlan and "vlanId" in vlan:
                vlan["id"] = vlan["vlanId"]
        for vrf in data["vrfs"]:
            if "id" not in vrf and "vrfId" in vrf:
                vrf["id"] = vrf["vrfId"]
        if progress:
            progress("Consultando endereços IP e seus respectivos customers no phpIPAM…")
        data["addresses"] = self.records("addresses/all/")
        return data


class NetBox(API):
    def __init__(self, url, token, verify=True):
        if not token:
            raise MigrationError("Informe o token do NetBox.")
        super().__init__(base_url(url) + "/api", verify)
        self.session.headers["Authorization"] = ("Bearer " if token.startswith("nbt_") else "Token ") + token

    def records(self, endpoint):
        path = f"{netbox_path(endpoint)}/?limit=200"
        result = []
        seen = set()
        while path:
            if path in seen:
                raise MigrationError("Paginação circular no NetBox.")
            seen.add(path)
            body = self.request("GET", path)
            if not isinstance(body, dict) or not isinstance(body.get("results"), list):
                raise MigrationError(f"Resposta inesperada do NetBox: {endpoint}")
            result.extend(body["results"])
            path = body.get("next")
        return result

    def create(self, endpoint, payload):
        return self.request("POST", f"{netbox_path(endpoint)}/", json=payload)

    def update(self, endpoint, object_id, payload):
        return self.request("PATCH", f"{netbox_path(endpoint)}/{object_id}/", json=payload)

    def delete_ip(self, object_id):
        if self.request('DELETE', f'ipam/ip-addresses/{object_id}/') is not None:
            raise MigrationError('O NetBox não confirmou a exclusão com HTTP 204.')

    def ip_binding(self, obj):
        if obj.get('nat_inside') or obj.get('nat_outside'):
            return 'NAT'
        if not obj.get('assigned_object_id') and not obj.get('assigned_object_type') and not obj.get('assigned_object'):
            return 'Sem vínculo'
        assigned = obj.get('assigned_object') or {}
        parent = assigned.get('device') or assigned.get('virtual_machine')
        if not parent or not parent.get('id'):
            return 'Vínculo não identificado'
        path = 'dcim/devices' if assigned.get('device') else 'virtualization/virtual-machines'
        device = self.request('GET', f"{path}/{int(parent['id'])}/")
        if any(ref(device.get(field)) == ref(obj['id']) for field in ('primary_ip4', 'primary_ip6')):
            return 'IP primário'
        if ref(device.get('oob_ip')) == ref(obj['id']):
            return 'Gerenciamento OOB'
        return 'Interface'

    def check_ip_removal(self, obj):
        binding = self.ip_binding(obj)
        if binding != 'Sem vínculo':
            raise MigrationError(f"IP #{obj['id']} protegido: {binding}. A exclusão exige um registro sem vínculo.")


def netbox_path(endpoint):
    return endpoint if "/" in endpoint else f"ipam/{endpoint}"


ENDPOINTS = {
    "Tenant": "tenancy/tenants",
    "VRF": "vrfs", "Grupo VLAN": "vlan-groups", "VLAN": "vlans",
    "Prefixo": "prefixes", "Endereço IP": "ip-addresses",
}

SOURCE_COLLECTIONS = {
    "Tenant": "customers", "VRF": "vrfs", "Grupo VLAN": "domains",
    "VLAN": "vlans", "Prefixo": "subnets", "Endereço IP": "addresses",
}


def source_key(kind, item_id):
    return f"{SOURCE_COLLECTIONS[kind]}:{item_id}"


ISSUE_GUIDANCE = {
    "dependency": ("Dependência indisponível", "Abra a dependência indicada, corrija sua correspondência ou seu cadastro e execute uma nova simulação."),
    "excluded_dependency": ("Dependência descartada", "Inclua novamente a dependência na seleção ou descarte os registros que dependem dela."),
    "review_required": ("Objeto fora do plano revisado", "Execute uma nova simulação para revisar e selecionar esse objeto antes de aplicá-lo."),
    "ambiguous": ("Correspondência ambígua", "Compare os candidatos e selecione o registro correto na resolução da ferramenta. A escolha libera as dependências relacionadas."),
    "conflict": ("Campos incompatíveis", "Compare os campos originais e atuais. Use a resolução para associar ao objeto existente ou preparar a atualização dos campos divergentes."),
    "tenant_conflict": ("Conflito de Tenant", "Confirme o customer responsável antes de escolher uma associação ou preparar a atualização do Tenant existente."),
    "invalid_source": ("Dados de origem inválidos", "Revise o cadastro de origem indicado, especialmente o endereço, a máscara, o nome e as referências. Corrija-o no phpIPAM e simule novamente."),
    "field_limit": ("Limite de campo do NetBox", "Ajuste o valor na origem e simule novamente. Para um registro existente, também é possível preservar o campo atual ao revisar a associação ou atualização."),
    "invalid_dns": ("Nome DNS incompatível", "Informe um DNS válido ou deixe o DNS vazio e preserve o hostname original nos comentários. A correção pode ser feita individualmente ou em lote."),
    "vlan_name_conflict": ("Nome de VLAN duplicado no grupo", "Use um nome único dentro do grupo VLAN, por exemplo adicionando o VID ao nome. Revise o nome sugerido pela ferramenta."),
    "ip_duplicate_write": ("IP duplicado impede atualização", "O NetBox rejeita alterações em IPs duplicados quando a unicidade está ativa. Associe ao registro correto preservando seus campos atuais, ou resolva os registros duplicados no NetBox antes de atualizar."),
    "network": ("Prefixo com bits de host", "Ajuste o endereço da sub-rede para o início da rede com a máscara informada e simule novamente."),
    "api": ("Validação da API", "Revise a mensagem devolvida pela API, as permissões e os campos obrigatórios do objeto. Corrija o cadastro ou as permissões e repita a simulação."),
    "migration": ("Conversão não concluída", "Consulte a mensagem e os campos do registro. Corrija a origem ou o destino conforme a causa apresentada e simule novamente."),
}


def issue_for(exc, rows_by_id):
    message = str(exc)
    code = getattr(exc, "code", "invalid_source")
    if code == "migration" and ("HTTP " in message or "Falha de conexão" in message):
        code = "api"
    if code == "migration" and ("IP fora" in message or "sem título" in message or "não encontrada na origem" in message):
        code = "invalid_source"
    if isinstance(exc, ValueError) and "has host bits set" in message:
        code = "network"
    title, hint = ISSUE_GUIDANCE.get(code, ISSUE_GUIDANCE["migration"])
    if code == "network":
        try:
            cidr = message.split(" has host bits set", 1)[0]
            hint = f"Confira o cadastro no phpIPAM. Para essa máscara, o endereço de rede é {ipaddress.ip_network(cidr, strict=False)}. Corrija-o e simule novamente."
        except ValueError:
            pass
    if code == "api" and "HTTP 403" in message:
        hint = "Confira se o token possui a permissão de leitura, criação ou alteração necessária para esse tipo de objeto."
    dependency = getattr(exc, "dependency", None)
    parent = rows_by_id.get(dependency, {})
    return dict(code=code, title=title, message=message, hint=hint, dependency=dependency,
                dependency_reason=parent.get("detail", ""))

SOURCE_TYPES = {
    "Tenant": "Customer",
    "VRF": "VRF", "Grupo VLAN": "Domínio L2", "VLAN": "VLAN",
    "Prefixo": "Sub-rede", "Endereço IP": "Endereço IP",
}

TARGET_FIELDS = {
    "Tenant": {"name": "Nome", "slug": "Slug", "group": "Grupo de Tenant", "description": "Descrição", "comments": "Comentários"},
    "VRF": {"name": "Nome", "rd": "RD", "tenant": "Tenant", "description": "Descrição"},
    "Grupo VLAN": {"name": "Nome", "slug": "Slug", "description": "Descrição"},
    "VLAN": {"vid": "VID", "name": "Nome", "group": "Grupo VLAN", "tenant": "Tenant", "status": "Status", "description": "Descrição", "comments": "Comentários"},
    "Prefixo": {"prefix": "Prefixo", "vrf": "VRF", "vlan": "VLAN", "tenant": "Tenant", "status": "Status",
                "description": "Descrição", "comments": "Comentários"},
    "Endereço IP": {"address": "Endereço", "vrf": "VRF", "tenant": "Tenant", "status": "Status",
                    "dns_name": "DNS", "description": "Descrição", "comments": "Comentários"},
}

TENANTED_TYPES = {"VRF", "VLAN", "Prefixo", "Endereço IP"}
UPDATE_FIELDS = {
    "Tenant": ("name", "slug", "description", "comments"),
    "VRF": ("name", "tenant", "description"),
    "Grupo VLAN": ("name", "description"),
    "VLAN": ("name", "tenant", "status", "description", "comments"),
    "Prefixo": ("vlan", "tenant", "status", "description", "comments"),
    "Endereço IP": ("address", "tenant", "status", "dns_name", "description", "comments"),
}
RELATION_FIELDS = {"tenant", "vrf", "vlan", "group"}
DNS_NAME_PATTERN = re.compile(r"^([0-9A-Za-z_-]+|\*)(\.[0-9A-Za-z_-]+)*\.?$")
IP_NONUNIQUE_ROLES = {'anycast', 'vip', 'vrrp', 'hsrp', 'glbp', 'carp'}
AUTOMATIC_RULES = {
    'dns': 'DNS incompatível — limpar DNS e preservar hostname nos comentários',
    'vlan_duplicate': 'VLAN duplicada — gerar nome único com o VID',
    'vrf_rd': 'RD incompatível — deixar vazio e preservar RD na descrição',
    'vlan_length': 'Nome de VLAN extenso — usar a sugestão dentro do limite',
    'ip_duplicate_reuse': 'IP duplicado — preservar o candidato já escolhido sem atualizar seus campos',
}
DEFAULT_AUTOMATIC_RULES = ('dns', 'vlan_duplicate', 'vrf_rd')


def write_field_limits(kind):
    return {"description": 200, "name": 64 if kind == "VLAN" else 100,
            "slug": 100, "rd": 21, "dns_name": 255}


def validate_write_fields(kind, payload):
    for field, limit in write_field_limits(kind).items():
        value = payload.get(field)
        if isinstance(value, str) and len(value) > limit:
            label = TARGET_FIELDS[kind][field]
            error = MigrationError(f"{label} tem {len(value)} caracteres. O NetBox aceita até {limit}.", "field_limit")
            suggestion = value.split('|', 1)[0][:limit] if field == 'name' else ('' if field == 'rd' else value[:limit])
            error.correction = dict(field=field, label=label, value=value, limit=limit, suggestion=suggestion)
            raise error
    if kind == "VLAN" and "vid" in payload and not 1 <= payload["vid"] <= 4094:
        raise MigrationError(f"VID {payload['vid']} fora do intervalo aceito pelo NetBox (1 a 4094).", "field_limit")
    dns = payload.get('dns_name')
    if dns and not DNS_NAME_PATTERN.fullmatch(dns):
        error = MigrationError("O nome DNS contém caracteres ou uma estrutura incompatível com o NetBox.", 'invalid_dns')
        error.correction = dict(field='dns_name', label='DNS', value=dns, limit=255, suggestion='')
        raise error
    for field in ('address', 'prefix'):
        if payload.get(field) and ipaddress.ip_interface(payload[field]).network.prefixlen == 0:
            raise MigrationError(f"O NetBox não aceita máscara /0 no campo {TARGET_FIELDS[kind][field]}.", 'invalid_source')
CUSTOMER_FIELDS = {
    "status": "Estado original", "tag": "Tag original", "contact_person": "Contato",
    "contact_mail": "E-mail", "contact_phone": "Telefone", "address": "Endereço",
    "city": "Cidade", "postcode": "CEP", "lat": "Latitude", "long": "Longitude", "note": "Nota",
}


def target_name(kind, obj):
    if kind == "VLAN":
        return f"{obj.get('vid', '')} · {clean(obj.get('name'))}"
    return clean(obj.get("prefix") or obj.get("address") or obj.get("name") or obj.get("id"))


def display_value(value):
    if value is None or value == "":
        return "—"
    if isinstance(value, dict):
        return clean(value.get("label") or value.get("display") or value.get("name") or value.get("value") or value.get("id")) or "—"
    return str(value)


def target_details(kind, obj, names):
    relations = {"vrf": "VRF", "vlan": "VLAN", "group": "Grupo VLAN", "tenant": "Tenant"}
    result = {}
    for field, label in TARGET_FIELDS[kind].items():
        value = obj.get(field)
        if field in relations and not (kind == "Tenant" and field == "group"):
            value = names[relations[field]].get(ref(value), value)
            if field == "vrf" and value is None:
                value = "Global"
        result[label] = display_value(value)
    return result


def normalized_field(field, value):
    if field in RELATION_FIELDS:
        return ref(value)
    if field == "status" and isinstance(value, dict):
        return value.get("value")
    if field == "address" and value:
        return str(ipaddress.ip_interface(value))
    if field == 'dns_name':
        return clean(value).lower()
    return "" if value is None else value


def field_differences(kind, obj, payload, names):
    original = target_details(kind, obj, names)
    expected = target_details(kind, payload, names)
    differences = []
    for field in UPDATE_FIELDS[kind]:
        if field not in payload:
            continue
        before = normalized_field(field, obj.get(field))
        after = normalized_field(field, payload[field])
        if before == after:
            continue
        label = TARGET_FIELDS[kind][field]
        differences.append(dict(field=field, label=label, before=original[label], after=expected[label],
                                before_key=before, after_key=expected[label] if field in RELATION_FIELDS else after,
                                suggested=after not in (None, "")))
    return differences


def row_context(fields):
    return " · ".join(fields[key] for key in ("Customer", "Tenant", "Seção", "Prefixo pai", "Grupo VLAN", "VRF", "VLAN", "DNS")
                      if fields.get(key) not in (None, "—", "Global"))


def key(kind, obj):
    if kind == "Tenant":
        return clean(obj.get("name")).casefold()
    if kind == "VRF":
        return clean(obj.get("rd")) or ("name", obj["name"])
    if kind == "Grupo VLAN":
        return obj["slug"]
    if kind == "VLAN":
        return ref(obj.get("group")), int(obj["vid"])
    if kind == "Prefixo":
        return ref(obj.get("vrf")), str(ipaddress.ip_network(obj["prefix"], strict=False))
    return ref(obj.get("vrf")), str(ipaddress.ip_interface(obj["address"]).ip)


def duplicate_ip_groups(objects):
    groups = defaultdict(list)
    for obj in objects:
        groups[key('Endereço IP', obj)].append(obj)
    return {group: items for group, items in groups.items() if len(items) > 1}


def ip_link_details(obj):
    assigned = obj.get('assigned_object') or {}
    parent = assigned.get('device') or assigned.get('virtual_machine') or {}
    return dict(interface_id=obj.get('assigned_object_id'), interface_name=assigned.get('name') or assigned.get('display'),
                device_id=parent.get('id'), device_name=parent.get('name') or parent.get('display'),
                device_type='virtualization/virtual-machines' if assigned.get('virtual_machine') else 'dcim/devices',
                has_nat=bool(obj.get('nat_inside') or obj.get('nat_outside')))


def named_path(index, item_id, parent_field, name_field):
    names = []
    seen = set()
    while item_id and item_id in index and item_id not in seen:
        seen.add(item_id)
        item = index[item_id]
        name = clean(item.get(name_field))
        if name:
            names.append(name)
        item_id = ref(item.get(parent_field))
    return " / ".join(reversed(names))


def migrate(source, target, dry_run=True, inventory=None, progress=None, snapshot=None, excluded=None, allowed=None,
            resolutions=None, approved_updates=None, record_progress=None):
    if snapshot is None:
        snapshot = {}
    excluded = set(excluded or ())
    resolutions = resolutions or {}
    approved_updates = approved_updates or {}
    if "source" not in snapshot:
        snapshot["source"] = source.snapshot(progress=progress) if progress else source.snapshot()
    data = snapshot["source"]
    stored_targets = snapshot.setdefault("targets", {})
    rows = []
    rows_by_id = {}
    lookup = {}
    originals = {}
    names = defaultdict(dict)
    matched_ids = defaultdict(set)
    linked_ids = defaultdict(set)
    updated_ids = defaultdict(set)
    tenant_slugs = defaultdict(list)
    created_from = {}
    mapped_by_source = {}
    for kind, endpoint in ENDPOINTS.items():
        if progress:
            progress(f"Verificando inventário do NetBox — {kind}.")
        lookup[kind] = defaultdict(list)
        if endpoint not in stored_targets:
            stored_targets[endpoint] = target.records(endpoint)
        originals[kind] = {ref(obj["id"]): obj for obj in stored_targets[endpoint]}
        for obj in originals[kind].values():
            candidate = dict(obj)
            lookup[kind][key(kind, obj)].append(candidate)
            if kind == "Tenant":
                tenant_slugs[clean(obj.get("slug"))].append(candidate)
            names[kind][ref(obj["id"])] = target_name(kind, obj)

    mappings = defaultdict(dict)

    def skip_write(row, previous_status, detail):
        if row["row_id"] in excluded:
            row.update(status="Descartado", previous_status=previous_status, detail=detail)
        else:
            message = "O objeto exige uma alteração que não estava selecionada no plano revisado."
            issue = issue_for(MigrationError(message, "review_required"), rows_by_id)
            row.update(status="Bloqueado", detail=message, issue=issue)

    def candidate_details(kind, obj, payload):
        item_id = ref(obj["id"])
        original = item_id in originals[kind]
        planned_row = created_from.get((kind, item_id))
        return dict(key=f"netbox:{item_id}" if original else f"source:{planned_row}",
                    **(ip_link_details(obj) if kind == 'Endereço IP' else {}),
                    target_id=obj["id"] if original else None, source_row=planned_row,
                    label=target_name(kind, obj), fields=target_details(kind, obj, names),
                    differences=field_differences(kind, obj, payload, names), can_update=original)

    def validate_vlan_name(payload, existing_id=None):
        group_id = ref(payload.get('group'))
        if group_id is None:
            return
        name = payload['name']
        used = {obj['name']: obj for (group, _), matches in lookup['VLAN'].items() if group == group_id
                for obj in matches if ref(obj['id']) != existing_id}
        if name not in used:
            return
        suffix = f"_{payload['vid']}"
        suggestion = name[:64 - len(suffix)] + suffix
        sequence = 2
        while suggestion in used:
            suffix = f"_{payload['vid']}_{sequence}"
            suggestion = name[:64 - len(suffix)] + suffix
            sequence += 1
        conflict = used[name]
        error = MigrationError(f"Nome '{name}' já utilizado no grupo VLAN pelo VID {conflict['vid']}. O VID {payload['vid']} precisa de um nome único.", 'vlan_name_conflict')
        error.correction = dict(field='name', label='Nome', value=name, limit=64, suggestion=suggestion)
        raise error

    def validate_ip_update(proposed, existing_id):
        vrf_id = ref(proposed.get('vrf'))
        vrf = originals['VRF'].get(vrf_id, {})
        enforce_unique = vrf.get('enforce_unique', True)
        duplicates = [obj for obj in lookup['Endereço IP'][key('Endereço IP', proposed)] if ref(obj['id']) != existing_id]
        def role(obj):
            value = obj.get('role')
            return value.get('value') if isinstance(value, dict) else value
        if enforce_unique and duplicates and (role(proposed) not in IP_NONUNIQUE_ROLES or any(role(obj) not in IP_NONUNIQUE_ROLES for obj in duplicates)):
            ids = ', '.join(str(obj['id']) for obj in duplicates)
            raise MigrationError(f"O IP {proposed['address']} possui outros registros na mesma VRF (IDs: {ids}). O NetBox rejeita a atualização com unicidade ativa.", 'ip_duplicate_write')
        address = ipaddress.ip_interface(proposed['address'])
        if proposed.get('assigned_object_id') and address.network.prefixlen not in (address.max_prefixlen - 1, address.max_prefixlen):
            if address.ip == address.network.network_address or (address.version == 4 and address.ip == address.network.broadcast_address):
                raise MigrationError('O IP está atribuído a uma interface e a máscara proposta o transforma em endereço de rede ou broadcast.', 'invalid_source')

    def apply_resolution(kind, row, payload, existing, candidate, resolution, discarded):
        existing_id = ref(existing["id"])
        row["resolved_candidate"] = candidate["key"]
        row["target_id"] = existing["id"] if candidate["can_update"] or not dry_run else None
        row["actual_fields"] = target_details(kind, originals[kind].get(existing_id, existing) if dry_run else existing, names)
        if resolution["action"] == "reuse":
            row.update(status="Associado", target_label=target_name(kind, existing),
                       target_context=row_context(target_details(kind, existing, names)),
                       detail="Correspondência aprovada. Os objetos dependentes usarão este registro.")
            return True
        if not candidate["can_update"]:
            raise MigrationError("A atualização exige um objeto já existente no NetBox.", "review_required")
        fields = set(resolution.get("fields", []))
        if not fields or not fields.issubset(UPDATE_FIELDS[kind]):
            raise MigrationError("Selecione campos válidos para atualizar.", "review_required")
        if kind == 'Endereço IP' and 'dns_name' in fields and 'dns_name' in resolution.get('corrections', {}):
            if 'comments' not in fields:
                original_dns = row['source_fields'].get('DNS', '')
                note = f'DNS original phpIPAM: {original_dns}'
                previous_comments = clean(existing.get('comments'))
                payload['comments'] = previous_comments if note in previous_comments.splitlines() else '\n'.join(filter(None, [previous_comments, note]))
            fields.add('comments')
        if kind == 'VLAN' and 'name' in fields and 'name' in resolution.get('corrections', {}):
            original_name = row['source_fields'].get('Nome', '')
            note = f'Nome original phpIPAM: {original_name}'
            if 'description' not in fields or note not in payload.get('description', ''):
                current_comments = clean(existing.get('comments'))
                payload['comments'] = current_comments if note in current_comments.splitlines() else '\n'.join(filter(None, [current_comments, note]))
                fields.add('comments')
        changes = [change for change in field_differences(kind, existing, payload, names) if change['field'] in fields]
        row["update_changes"] = changes
        if not changes:
            row.update(status="Associado", target_label=target_name(kind, existing),
                       target_context=row_context(target_details(kind, existing, names)),
                       detail="Os campos selecionados já correspondem ao registro do NetBox.")
            return True
        if discarded or (allowed is not None and allowed.get(row["row_id"]) != "Atualizar"):
            skip_write(row, "Atualizar", "Atualização descartada da seleção de migração.")
            return False
        if existing_id in updated_ids[kind]:
            raise MigrationError("Outro registro da origem já planejou uma atualização deste objeto. Revise as duas resoluções.", "conflict")
        if not dry_run and allowed is not None:
            approval = approved_updates.get(row["row_id"], {})
            if approval.get("target_id") != existing["id"] or approval.get("changes") != changes:
                raise MigrationError("Os campos atuais ou previstos mudaram desde a aprovação da atualização. Simule novamente.", "review_required")
        patch = {change["field"]: payload[change["field"]] for change in changes}
        validate_write_fields(kind, patch)
        proposed = {**existing, **patch}
        if kind == 'VLAN' and 'name' in patch:
            validate_vlan_name(proposed, existing_id)
        if kind == 'Endereço IP':
            validate_ip_update(proposed, existing_id)
        old_key, new_key = key(kind, existing), key(kind, proposed)
        old_slug, new_slug = clean(existing.get("slug")), clean(proposed.get("slug"))
        if kind == "Tenant" and (old_key != new_key or old_slug != new_slug):
            collisions = lookup[kind][new_key] + tenant_slugs[new_slug]
            if any(ref(obj["id"]) != existing_id for obj in collisions):
                raise MigrationError("O nome ou slug resultante corresponde a outro Tenant do NetBox. Revise a resolução.", "conflict")
        if dry_run:
            existing.update(patch)
        else:
            updated = target.update(ENDPOINTS[kind], existing["id"], patch)
            if ref(updated.get("id")) != existing_id:
                raise MigrationError("O NetBox não confirmou a atualização do objeto.")
            if any(normalized_field(field, updated.get(field)) != normalized_field(field, value)
                   for field, value in patch.items()):
                raise MigrationError("O NetBox retornou campos diferentes dos valores aprovados na atualização.")
            existing.update(updated)
            row["actual_fields"] = target_details(kind, existing, names)
        if old_key != new_key:
            lookup[kind][old_key].remove(existing)
            lookup[kind][new_key].append(existing)
        if kind == "Tenant" and old_slug != new_slug:
            tenant_slugs[old_slug].remove(existing)
            tenant_slugs[new_slug].append(existing)
        updated_ids[kind].add(existing_id)
        row.update(status="Atualizar" if dry_run else "Atualizado",
                   target_label=target_name(kind, existing), target_context=row_context(target_details(kind, existing, names)),
                   detail=f"{'Atualizar' if dry_run else 'Atualizados'} {len(changes)} campo(s) do registro existente.")
        return True

    def ensure(kind, item, row, payload):
        discarded = row["row_id"] in excluded
        matches = lookup[kind][key(kind, payload)]
        if kind == "Tenant":
            matches = list({ref(obj["id"]): obj for obj in matches + tenant_slugs[payload["slug"]]}.values())
        row["candidates"] = [candidate_details(kind, obj, payload) for obj in matches]
        resolution = resolutions.get(row["row_id"])
        if resolution and resolution.get('action') != 'correct':
            chosen = resolution.get("candidate", "")
            previous_target = mapped_by_source.get(chosen.removeprefix("source:")) if chosen.startswith("source:") else None
            selected = next(((obj, candidate) for obj, candidate in zip(matches, row["candidates"])
                             if candidate["key"] == chosen or (previous_target and ref(obj["id"]) == previous_target)), None)
            if selected is None:
                raise MigrationError("O candidato escolhido não está mais disponível para esta correspondência.", "review_required")
            existing, candidate = selected
            existing_id = ref(existing["id"])
            row["existing_ids"] = [existing_id] if existing_id in originals[kind] else []
            matched_ids[kind].update(row["existing_ids"])
            if not apply_resolution(kind, row, payload, existing, candidate, resolution, discarded):
                return
            names[kind][existing_id] = target_name(kind, existing)
            mappings[kind][str(item["id"])] = existing["id"]
            mapped_by_source[row["row_id"]] = existing_id
            if discarded:
                row.update(status="Descartado", previous_status=row["status"], detail="Descartado da execução. A associação aprovada permanece disponível para as dependências.")
            return
        initial_matches = [ref(obj["id"]) for obj in matches if ref(obj["id"]) in originals[kind]]
        matched_ids[kind].update(initial_matches)
        row["existing_ids"] = initial_matches
        if len(matches) > 1:
            raise MigrationError("Mais de um registro correspondente no NetBox (IDs: " + ", ".join(initial_matches) + ").", "ambiguous")
        if matches:
            existing = matches[0]
            existing_id = ref(existing["id"])
            if existing_id in originals[kind] or not dry_run:
                row["target_id"] = existing["id"]
                actual = originals[kind].get(existing_id, existing) if dry_run else existing
                row["actual_fields"] = target_details(kind, actual, names)
            # A chave identifica o objeto, mas relações e máscara precisam ser compatíveis.
            checks = {"Tenant": ("name",), "VRF": ("name",), "Grupo VLAN": ("name",), "VLAN": ("name",),
                      "Prefixo": ("vlan",), "Endereço IP": ("address",)}[kind]
            for field in checks:
                left, right = existing.get(field), payload.get(field)
                if field == "vlan":
                    left, right = ref(left), ref(right)
                elif field == "address":
                    left, right = str(ipaddress.ip_interface(left)), str(ipaddress.ip_interface(right))
                elif kind == "Tenant":
                    left, right = clean(left).casefold(), clean(right).casefold()
                if left != right:
                    row["conflict_field"] = field
                    raise MigrationError(f"Registro correspondente com {TARGET_FIELDS[kind].get(field, field)} diferente.", "conflict")
            desired_tenant = ref(payload.get("tenant"))
            current_tenant = ref(existing.get("tenant"))
            if kind in TENANTED_TYPES and desired_tenant and current_tenant != desired_tenant:
                if current_tenant:
                    row["conflict_field"] = "tenant"
                    raise MigrationError("O objeto correspondente já está vinculado a outro Tenant.", "tenant_conflict")
                if not initial_matches:
                    raise MigrationError("Outro registro da origem mapeou este objeto sem o Tenant indicado. Revise o vínculo.", "tenant_conflict")
                if discarded or (allowed is not None and allowed.get(row["row_id"]) != "Vincular"):
                    skip_write(row, "Vincular", "Vinculação ao Tenant descartada. O objeto precisa desse vínculo para atender às dependências.")
                    return
                if kind == 'Endereço IP':
                    validate_ip_update({**existing, 'tenant': payload['tenant']}, existing_id)
                if dry_run:
                    existing["tenant"] = payload["tenant"]
                else:
                    updated = target.update(ENDPOINTS[kind], existing["id"], {"tenant": payload["tenant"]})
                    if ref(updated.get("id")) != existing_id or ref(updated.get("tenant")) != desired_tenant:
                        raise MigrationError("O NetBox não confirmou a vinculação ao Tenant.")
                    existing.update(updated)
                    row["actual_fields"] = target_details(kind, existing, names)
                linked_ids[kind].add(existing_id)
                row["status"] = "Vincular" if dry_run else "Vinculado"
                row["detail"] = ("Vincular o Tenant ao registro existente." if dry_run else "Tenant vinculado ao registro existente.")
            elif initial_matches and existing_id not in linked_ids[kind]:
                row["status"] = "Existente"
                row["detail"] = "Registro correspondente no NetBox. Será reutilizado com os campos atuais." if dry_run else "Registro reutilizado com os campos atuais."
            else:
                row["status"] = "Reutilizado"
                row["detail"] = "Outro registro da origem aponta para o mesmo objeto desta migração."
        else:
            if discarded or (allowed is not None and allowed.get(row["row_id"]) != "Planejado"):
                skip_write(row, "Planejado", "Criação descartada da seleção de migração.")
                return
            validate_write_fields(kind, payload)
            if kind == 'VLAN':
                validate_vlan_name(payload)
            existing = {"id": -(len(rows) + 1), **payload} if dry_run else target.create(ENDPOINTS[kind], payload)
            if "id" not in existing:
                raise MigrationError("O NetBox não retornou um ID.")
            lookup[kind][key(kind, payload)].append(existing)
            created_from[(kind, ref(existing["id"]))] = row["row_id"]
            if kind == "Tenant":
                tenant_slugs[payload["slug"]].append(existing)
            row["status"] = "Planejado" if dry_run else "Criado"
            if not dry_run:
                row["target_id"] = existing["id"]
                row["actual_fields"] = target_details(kind, existing, names)
        names[kind][ref(existing["id"])] = target_name(kind, existing)
        mappings[kind][str(item["id"])] = existing["id"]
        mapped_by_source[row["row_id"]] = ref(existing["id"])
        if discarded:
            row.update(status="Descartado", previous_status=row["status"],
                       detail="Descartado da execução. Uma correspondência compatível permanece disponível para as dependências.")

    def relation(kind, value):
        value = ref(value)
        if value is None:
            return None
        if value not in mappings[kind]:
            source_type = SOURCE_TYPES[kind]
            dependency = source_key(kind, value)
            parent = rows_by_id.get(dependency, {})
            if parent.get("status") in ("Descartado", "Bloqueado"):
                raise MigrationError(f"Dependência {source_type} #{value} descartada ou bloqueada.", "excluded_dependency", dependency)
            raise MigrationError(f"Dependência indisponível: {source_type} phpIPAM #{value} → {kind}.", "dependency", dependency)
        return mappings[kind][value]

    sections = {str(item["id"]): item for item in data["sections"]}
    subnets = {str(item["id"]): item for item in data["subnets"]}
    source_names = {
        "customers": {ref(item.get("id")): clean(item.get("title")) for item in data.get("customers", [])},
        "vrfs": {ref(item.get("id")): clean(item.get("name")) for item in data["vrfs"]},
        "domains": {ref(item.get("id")): clean(item.get("name")) for item in data["domains"]},
        "vlans": {ref(item.get("id")): f"{item.get('number', '')} · {clean(item.get('name'))}" for item in data["vlans"]},
    }
    tags = {str(item["id"]): clean(item.get("type") or item.get("name")).lower() for item in data["tags"]}
    statuses = {"used": "active", "online": "active", "active": "active",
                "reserved": "reserved", "dhcp": "dhcp", "deprecated": "deprecated",
                "offline": "deprecated"}

    def source_relation(collection, value):
        item_id = ref(value)
        if item_id is None:
            return "Global" if collection == "vrfs" else "—"
        return source_names[collection].get(item_id) or f"#{item_id}"

    def source_subnet_label(item):
        address, mask = item.get("subnet"), item.get("mask")
        return f"{address}/{mask}" if address and mask not in (None, "") else clean(address)

    def dependencies_for(kind, item):
        refs = [("Tenant", item.get("customer_id"))] if kind in TENANTED_TYPES else []
        if kind == "VLAN":
            refs.append(("Grupo VLAN", item.get("domainId")))
        elif kind == "Prefixo":
            refs.extend((("VRF", item.get("vrfId")), ("VLAN", item.get("vlanId"))))
        elif kind == "Endereço IP":
            subnet = subnets.get(ref(item.get("subnetId")), {})
            refs.extend((("Prefixo", item.get("subnetId")), ("VRF", subnet.get("vrfId"))))
        return [dict(row_id=source_key(dependency_kind, dependency_id), kind=dependency_kind,
                     source_id=dependency_id)
                for dependency_kind, value in refs if (dependency_id := ref(value)) is not None]

    def describe_source(kind, item):
        fields = {"ID": display_value(item.get("id"))}
        if kind == "Tenant":
            label = clean(item.get("title")) or f"#{item.get('id')}"
            fields["Nome"] = label
            for field, title in CUSTOMER_FIELDS.items():
                if item.get(field) not in (None, ""):
                    fields[title] = display_value(item[field])
        elif kind in ("VRF", "Grupo VLAN", "VLAN"):
            label = clean(item.get("name")) or f"#{item.get('id')}"
            fields["Nome"] = label
            if kind == "VRF":
                fields["RD"] = display_value(item.get("rd"))
            if kind == "VLAN":
                fields["VID"] = display_value(item.get("number"))
                fields["Grupo VLAN"] = source_relation("domains", item.get("domainId"))
                label = f"{fields['VID']} · {label}"
        elif kind == "Prefixo":
            label = source_subnet_label(item)
            if flag(item.get("isFolder")):
                label = clean(item.get("description")) or f"Pasta #{item.get('id')}"
            fields["Sub-rede"] = label
            fields["Seção"] = named_path(sections, ref(item.get("sectionId")), "masterSection", "name") or "—"
            fields["VRF"] = source_relation("vrfs", item.get("vrfId"))
            fields["VLAN"] = source_relation("vlans", item.get("vlanId"))
            state = ref(item.get("state", item.get("tag")))
            fields["Estado"] = display_value(tags.get(state, state))
        else:
            label = clean(item.get("ip")) or f"#{item.get('id')}"
            subnet = subnets.get(ref(item.get("subnetId")), {})
            fields["IP"] = label
            fields["Prefixo pai"] = source_subnet_label(subnet) or display_value(item.get("subnetId"))
            fields["VRF"] = source_relation("vrfs", subnet.get("vrfId"))
            fields["DNS"] = display_value(item.get("hostname"))
            tag = ref(item.get("tag"))
            fields["Estado"] = display_value(tags.get(tag, tag))
            for field, title in (("note", "Nota"), ("mac", "MAC"), ("owner", "Responsável"), ("port", "Porta"), ("deviceId", "Dispositivo")):
                if ref(item.get(field)):
                    fields[title] = display_value(item[field])
            if flag(item.get("is_gateway")):
                fields["Gateway"] = "Sim"
        if kind in TENANTED_TYPES:
            fields["Customer"] = source_relation("customers", item.get("customer_id"))
            fields["Customer ID"] = display_value(ref(item.get("customer_id")))
        fields["Descrição"] = display_value(item.get("description"))
        return label, fields

    def payload_for(kind, item):
        description = clean(item.get("description"))
        if kind == "Tenant":
            title = clean(item.get("title"))
            if not title:
                raise MigrationError("Customer sem título para criação do Tenant.", "invalid_source")
            name = title
            details = [f"Customer phpIPAM #{item['id']}"]
            if len(name) > 100:
                suffix = f" [#{item['id']}]"
                name = title[:100 - len(suffix)].rstrip() + suffix
                details.append(f"Nome original: {title}")
            details.extend(f"{label}: {item[field]}" for field, label in CUSTOMER_FIELDS.items()
                           if item.get(field) not in (None, ""))
            ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
            return dict(name=name, slug=slug(ascii_name) or f"phpipam-customer-{item['id']}",
                        description=(description or clean(item.get("note")))[:200], comments="\n".join(details))
        tenant = relation("Tenant", item.get("customer_id")) if kind in TENANTED_TYPES else None
        if kind == "VRF":
            return dict(name=clean(item["name"]), rd=clean(item.get("rd")) or None, tenant=tenant, description=description)
        if kind == "Grupo VLAN":
            name = clean(item["name"])
            return dict(name=name, slug=slug(name) or f"phpipam-{item['id']}", description=description)
        if kind == "VLAN":
            return dict(name=clean(item.get("name")) or f"VLAN {item['number']}", vid=int(item["number"]),
                        group=relation("Grupo VLAN", item.get("domainId")), tenant=tenant, status="active", description=description)
        if kind == "Prefixo":
            network = ipaddress.ip_network(f"{item['subnet']}/{item['mask']}", strict=True)
            section = named_path(sections, ref(item.get("sectionId")), "masterSection", "name")
            folder = named_path(subnets, ref(item.get("masterSubnetId")), "masterSubnetId", "description")
            original_state = item.get("state", item.get("tag"))
            status = statuses.get(tags.get(ref(original_state)), "active")
            return dict(prefix=str(network), vrf=relation("VRF", item.get("vrfId")),
                        vlan=relation("VLAN", item.get("vlanId")), tenant=tenant,
                        status=status if status in ("active", "reserved", "deprecated") else "active",
                        description=description, comments="\n".join(filter(None, [
                            f"phpIPAM — seção: {section}" if section else "",
                            f"Caminho: {folder}" if folder else "",
                            f"Estado original: {tags.get(ref(original_state), original_state)}" if ref(original_state) else "",
                        ])))
        subnet = subnets.get(ref(item.get("subnetId")))
        if subnet is None:
            raise MigrationError(f"Sub-rede phpIPAM #{item.get('subnetId')} não encontrada na origem.", "dependency", source_key("Prefixo", item.get("subnetId")))
        relation("Prefixo", item["subnetId"])
        network = ipaddress.ip_network(f"{subnet['subnet']}/{subnet['mask']}")
        address = ipaddress.ip_address(item["ip"])
        if address not in network:
            raise MigrationError("IP fora do prefixo informado.", "invalid_source")
        details = []
        for field, label in (("note", "Nota"), ("mac", "MAC"), ("owner", "Responsável"),
                             ("port", "Porta"), ("deviceId", "ID do dispositivo"), ("tag", "Tag original")):
            if ref(item.get(field)):
                details.append(f"{label}: {item[field]}")
        if flag(item.get("is_gateway")):
            details.append("Gateway: sim")
        return dict(address=f"{address}/{network.prefixlen}", vrf=relation("VRF", subnet.get("vrfId")), tenant=tenant,
                    status=statuses.get(tags.get(ref(item.get("tag"))), "active"),
                    dns_name=clean(item.get("hostname")).lower(), description=description, comments="\n".join(details))

    total_records = sum(len(data.get(collection, [])) for collection in SOURCE_COLLECTIONS.values())
    for kind, collection in SOURCE_COLLECTIONS.items():
        items = data.get(collection, [])
        for index, item in enumerate(items, 1):
            if (progress or record_progress) and (index == 1 or index % 25 == 0 or index == len(items)):
                action = "Comparando" if dry_run else "Processando"
                message = f"{action} {kind} — registro {index} de {len(items)}."
                if record_progress:
                    record_progress(message, dict(completed=len(rows), total=total_records,
                                                  category=kind, index=index, category_total=len(items)))
                else:
                    progress(message)
            label, source_fields = describe_source(kind, item)
            row = dict(kind=kind, label=label, source_type=SOURCE_TYPES[kind], source_label=label,
                       row_id=source_key(kind, item.get("id")), selectable=True, issue=None, dependencies=dependencies_for(kind, item),
                       candidates=[], resolution=resolutions.get(source_key(kind, item.get("id"))), update_changes=[],
                       customer_id=ref(item.get("id")) if kind == "Tenant" else ref(item.get("customer_id")),
                       source_fields=source_fields, source_context=row_context(source_fields),
                       target_label="—", target_fields={}, target_context="", actual_fields={},
                       target_id=None, existing_ids=[], detail="", status="Erro")
            if kind == "Prefixo" and flag(item.get("isFolder")):
                row.update(status="Ignorado", selectable=False, source_type="Pasta", detail="Pasta do phpIPAM; a hierarquia é registrada nos comentários dos prefixos.")
                rows.append(row)
                rows_by_id[row["row_id"]] = row
                continue
            try:
                payload = payload_for(kind, item)
                corrections = (row['resolution'] or {}).get('corrections', {})
                for field, value in corrections.items():
                    if field in ('name', 'rd', 'description', 'dns_name', 'slug') and field in payload:
                        original = payload[field]
                        payload[field] = (value or None) if field == 'rd' else value.lower() if field == 'dns_name' else value
                        if field == 'dns_name' and original != payload[field]:
                            original_dns = clean(item.get('hostname'))
                            payload['comments'] = '\n'.join(filter(None, [payload.get('comments'), f'DNS original phpIPAM: {original_dns}']))
                        if field in ('name', 'rd') and original != payload[field]:
                            description = '\n'.join(filter(None, [payload.get('description'), f'{TARGET_FIELDS[kind][field]} original phpIPAM: {original}']))
                            if len(description) <= 200:
                                payload['description'] = description
                            elif kind == 'VLAN':
                                payload['comments'] = '\n'.join(filter(None, [payload.get('comments'), f'Nome original phpIPAM: {original}']))
                expected = target_details(kind, payload, names)
                row.update(label=target_name(kind, payload), target_label=target_name(kind, payload),
                           target_fields=expected, target_context=row_context(expected))
                ensure(kind, item, row, payload)
            except (MigrationError, ValueError, KeyError, TypeError) as exc:
                if getattr(exc, 'correction', None):
                    row['field_correction'] = exc.correction
                issue = issue_for(exc, rows_by_id)
                status = "Bloqueado" if issue["code"] == "excluded_dependency" else "Erro"
                if row["row_id"] in excluded:
                    row.update(status="Descartado", previous_status=status, detail="Registro descartado da seleção.", issue=issue)
                else:
                    row.update(status=status, detail=str(exc), issue=issue)
            rows.append(row)
            rows_by_id[row["row_id"]] = row

    if inventory is not None:
        customers_by_tenant = {ref(target_id): customer_id for customer_id, target_id in mappings["Tenant"].items()}
        for kind, objects in originals.items():
            unmatched = []
            for item_id, obj in objects.items():
                if item_id in matched_ids[kind]:
                    continue
                actual = target_details(kind, obj, names)
                unmatched.append(dict(kind=kind, label=target_name(kind, obj), source_type="—", source_label="—",
                                      row_id=f"netbox:{kind}:{item_id}", selectable=False, issue=None, dependencies=[],
                                      candidates=[], resolution=None, update_changes=[],
                                      customer_id=customers_by_tenant.get(ref(obj.get("tenant"))),
                                      source_fields={}, source_context="", target_label=target_name(kind, obj),
                                      target_fields={}, target_context=row_context(actual), actual_fields=actual,
                                      target_id=obj["id"], existing_ids=[item_id], status="Somente NetBox",
                                      detail="Objeto do NetBox sem correspondência identificada na origem."))
            inventory[kind] = {"total": len(objects), "unmatched": unmatched}

    return rows, Counter(row["status"] for row in rows)


def automatic_resolution(row, previous, rules):
    """Return a deterministic correction only for a currently rejected record."""
    if row['status'] != 'Erro':
        return None, None
    correction = row.get('field_correction') or {}
    field = correction.get('field')
    kind = row['kind']
    issue = (row.get('issue') or {}).get('code')
    rule = None
    value = None
    if field == 'dns_name' and kind == 'Endereço IP' and 'dns' in rules:
        rule, value = 'dns', ''
    elif field == 'name' and kind == 'VLAN' and issue == 'vlan_name_conflict' and 'vlan_duplicate' in rules:
        rule, value = 'vlan_duplicate', correction['suggestion']
    elif field == 'name' and kind == 'VLAN' and issue == 'field_limit' and 'vlan_length' in rules:
        rule, value = 'vlan_length', correction['suggestion']
    elif field == 'rd' and kind == 'VRF' and 'vrf_rd' in rules:
        description = row['target_fields'].get('Descrição', '—')
        original = f"RD original phpIPAM: {correction['value']}"
        if len('\n'.join(filter(None, [description if description != '—' else '', original]))) <= 200:
            rule, value = 'vrf_rd', ''
    elif issue == 'ip_duplicate_write' and 'ip_duplicate_reuse' in rules and previous.get('action') == 'update':
        # The candidate was explicitly selected earlier. Never guess a candidate for an ambiguous IP.
        return 'ip_duplicate_reuse', {**previous, 'action': 'reuse', 'fields': []}
    if rule is None or previous.get('action') == 'reuse':
        return None, None
    if previous.get('action') == 'update' and field not in previous.get('fields', []):
        return None, None
    if previous.get('corrections', {}).get(field) == value:
        return None, None
    if not isinstance(value, str) or len(value) > correction['limit'] or (field == 'name' and not value.strip()):
        return None, None
    # Existing objects must still pass the regular correspondence/field approval path.
    decision = {**(previous or {'action': 'correct'}),
                'corrections': {**previous.get('corrections', {}), field: value}}
    return rule, decision


def apply_automatic_rules(snapshot, excluded, resolutions, rules, rows, inventory, exempt=None):
    """Apply enabled rules to the cached simulation and recalculate dependency chains."""
    decisions = dict(resolutions)
    counts = Counter()
    seen = set()
    exempt = set(exempt or ())
    while rules:
        proposed = {}
        for row in rows:
            row_id = row['row_id']
            rule, decision = automatic_resolution(row, decisions.get(row_id, {}), rules)
            if decision is None or row_id in excluded or row_id in exempt:
                continue
            correction = decision.get('corrections', {})
            signature = (row_id, rule, decision['action'], tuple(sorted(correction.items())))
            if signature in seen:
                continue
            seen.add(signature)
            proposed[row_id] = decision
            counts[rule] += 1
        if not proposed:
            break
        decisions.update(proposed)
        inventory = {}
        rows, _ = migrate(None, None, snapshot=snapshot, excluded=excluded, resolutions=decisions, inventory=inventory)
    return rows, inventory, decisions, dict(counts)
