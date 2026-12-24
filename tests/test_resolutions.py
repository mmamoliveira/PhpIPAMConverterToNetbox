import unittest

from migration import DEFAULT_AUTOMATIC_RULES, ENDPOINTS, apply_automatic_rules, migrate


class Source:
    def snapshot(self):
        return {
            "customers": [{"id": 16, "title": "EXAMPLE IT", "note": "Source note"}],
            "sections": [], "domains": [{"id": 1, "name": "DC"}], "vrfs": [],
            "vlans": [
                {"id": 1, "name": "Primary", "number": 10, "domainId": 1, "customer_id": 16},
                {"id": 2, "name": "Alias", "number": 10, "domainId": 1, "customer_id": 16},
            ],
            "subnets": [{"id": 1, "subnet": "10.10.0.0", "mask": 24, "vlanId": 2, "customer_id": 16}],
            "addresses": [{"id": 1, "ip": "10.10.0.1", "subnetId": 1, "customer_id": 16}],
            "tags": [],
        }


class Target:
    def __init__(self):
        self.data = {endpoint: [] for endpoint in ENDPOINTS.values()}
        self.data["tenancy/tenants"] = [{"id": 37, "name": "[EXAMPLE IT]", "slug": "example-it", "comments": "Keep this note"}]
        self.actions = []

    def records(self, endpoint):
        return self.data[endpoint]

    def create(self, endpoint, payload):
        self.actions.append(("POST", endpoint, payload))
        obj = {"id": 100 + len(self.actions), **payload}
        self.data[endpoint].append(obj)
        return obj

    def update(self, endpoint, object_id, payload):
        self.actions.append(("PATCH", endpoint, payload))
        obj = next(obj for obj in self.data[endpoint] if obj["id"] == object_id)
        obj.update(payload)
        return obj


class ResolutionTest(unittest.TestCase):
    def test_automatic_rules_recalculate_dependencies_until_all_supported_errors_are_resolved(self):
        class RuleSource(Source):
            def snapshot(self):
                data = super().snapshot()
                data['customers'] = []
                data['vrfs'] = [{'id':1, 'name':'VRF', 'rd':'EXAMPLE_ROUTER-REGION_CORE:1'}]
                data['vlans'][0].pop('customer_id')
                data['vlans'][1] = {'id':2, 'name':'Primary', 'number':11, 'domainId':1}
                data['subnets'][0] = {'id':1, 'subnet':'10.10.0.0', 'mask':24, 'vlanId':2, 'vrfId':1}
                data['addresses'][0] = {'id':1, 'ip':'10.10.0.1', 'subnetId':1, 'hostname':'FGT(Node:108)'}
                return data

        target = Target()
        snapshot, inventory = {}, {}
        rows, _ = migrate(RuleSource(), target, snapshot=snapshot, inventory=inventory)
        self.assertEqual(sum(row['status'] == 'Erro' for row in rows), 4)
        rows, inventory, decisions, counts = apply_automatic_rules(snapshot, set(), {}, DEFAULT_AUTOMATIC_RULES, rows, inventory)
        self.assertEqual(counts, {'vrf_rd':1, 'vlan_duplicate':1, 'dns':1})
        self.assertFalse(any(row['status'] == 'Erro' for row in rows))
        self.assertEqual(decisions['vlans:2']['corrections']['name'], 'Primary_11')
        self.assertEqual(decisions['addresses:1']['corrections']['dns_name'], '')
        self.assertEqual(decisions['vrfs:1']['corrections']['rd'], '')
        self.assertFalse(target.actions)
        rows, inventory, same_decisions, counts = apply_automatic_rules(snapshot, set(), decisions, DEFAULT_AUTOMATIC_RULES, rows, inventory)
        self.assertEqual(same_decisions, decisions)
        self.assertFalse(counts)

    def test_duplicate_vlan_name_detected_before_write(self):
        class DuplicateVlanSource(Source):
            def snapshot(self):
                data = super().snapshot()
                data['vlans'][1].update(name='Primary', number=11)
                return data

        target = Target()
        decisions = {'customers:16': self.resolutions('reuse')['customers:16']}
        rows, _ = migrate(DuplicateVlanSource(), target, resolutions=decisions)
        vlan = next(row for row in rows if row['row_id'] == 'vlans:2')
        self.assertEqual(vlan['issue']['code'], 'vlan_name_conflict')
        self.assertEqual(vlan['field_correction']['suggestion'], 'Primary_11')
        decisions['vlans:2'] = {'action':'correct', 'corrections':{'name':'Primary_11'}}
        rows, _ = migrate(DuplicateVlanSource(), target, resolutions=decisions)
        self.assertFalse(any(row['status'] == 'Erro' for row in rows))
        self.assertFalse(target.actions)

    def test_invalid_dns_detected_and_original_preserved(self):
        class InvalidDNSSource(Source):
            def snapshot(self):
                data = super().snapshot()
                data['addresses'][0]['hostname'] = 'FGT(Node:108)'
                return data

        target = Target()
        decisions = self.resolutions('reuse')
        rows, _ = migrate(InvalidDNSSource(), target, resolutions=decisions)
        address = next(row for row in rows if row['row_id'] == 'addresses:1')
        self.assertEqual(address['issue']['code'], 'invalid_dns')
        decisions['addresses:1'] = {'action':'correct', 'corrections':{'dns_name':''}}
        rows, _ = migrate(InvalidDNSSource(), target, resolutions=decisions)
        self.assertFalse(any(row['status'] == 'Erro' for row in rows))
        self.assertFalse(target.actions)
        allowed = {row['row_id']:row['status'] for row in rows if row['status'] == 'Planejado'}
        migrate(InvalidDNSSource(), target, dry_run=False, resolutions=decisions, allowed=allowed)
        address = target.data['ip-addresses'][0]
        self.assertEqual(address['dns_name'], '')
        self.assertIn('FGT(Node:108)', address['comments'])

    def test_ip_duplicate_update_blocked_during_preview(self):
        class DNSSource(Source):
            def snapshot(self):
                data = super().snapshot()
                data['addresses'][0]['hostname'] = 'HOST-1'
                return data

        target = Target()
        target.data['ip-addresses'] = [{'id':185,'address':'10.10.0.1/24','tenant':37,'dns_name':''},
                                       {'id':186,'address':'10.10.0.1/24','tenant':37,'dns_name':''}]
        decisions = self.resolutions('reuse')
        decisions['addresses:1'] = {'candidate':'netbox:186','action':'update','fields':['dns_name']}
        rows, _ = migrate(DNSSource(), target, resolutions=decisions)
        address = next(row for row in rows if row['row_id'] == 'addresses:1')
        self.assertEqual(address['issue']['code'], 'ip_duplicate_write')
        self.assertFalse(target.actions)
        decisions['addresses:1'] = {'candidate':'netbox:186','action':'reuse','fields':[]}
        rows, _ = migrate(DNSSource(), target, resolutions=decisions)
        self.assertEqual(next(row for row in rows if row['row_id'] == 'addresses:1')['status'], 'Associado')

    def test_dns_update_uses_netbox_lowercase_value(self):
        class DNSSource(Source):
            def snapshot(self):
                data = super().snapshot()
                data['addresses'][0]['hostname'] = 'HOST-1'
                return data

        target = Target()
        target.data['ip-addresses'] = [{'id':186,'address':'10.10.0.1/24','tenant':37,'dns_name':''}]
        decisions = self.resolutions('reuse')
        decisions['addresses:1'] = {'candidate':'netbox:186','action':'update','fields':['dns_name']}
        rows, _ = migrate(DNSSource(), target, resolutions=decisions)
        ip = next(row for row in rows if row['row_id'] == 'addresses:1')
        self.assertEqual(ip['update_changes'][0]['after'], 'host-1')
        allowed = {row['row_id']: row['status'] for row in rows if row['status'] in ('Planejado','Atualizar')}
        approved = {ip['row_id']:{'target_id':186,'changes':ip['update_changes']}}
        rows, _ = migrate(DNSSource(), target, dry_run=False, resolutions=decisions, allowed=allowed, approved_updates=approved)
        self.assertEqual(next(row for row in rows if row['row_id'] == 'addresses:1')['status'], 'Atualizado')
        self.assertEqual(target.data['ip-addresses'][0]['dns_name'],'host-1')

    def test_field_limits_are_reported_in_preview_before_creation(self):
        class InvalidSource(Source):
            def snapshot(self):
                data = super().snapshot()
                data["vlans"][0]["number"] = 4095
                return data

        target = Target()
        rows, _ = migrate(InvalidSource(), target, resolutions=self.resolutions("reuse"))
        vlan = next(row for row in rows if row["row_id"] == "vlans:1")
        self.assertEqual(vlan["issue"]["code"], "field_limit")
        self.assertFalse(target.actions)

    def test_corrected_name_and_rd_are_used_by_plan_and_import(self):
        class InvalidSource(Source):
            def snapshot(self):
                data = super().snapshot()
                data['vrfs'] = [{'id': 1, 'name': 'VRF', 'rd': 'EXAMPLE_ROUTER-REGION_CORE:1'}]
                data['vlans'][0]['name'] = 'Primary|' * 10
                data['vlans'] = data['vlans'][:1]
                data['subnets'][0].update(vlanId=1, vrfId=1)
                return data

        target = Target()
        resolutions = {'customers:16': self.resolutions('reuse')['customers:16'],
                       'vrfs:1': {'action': 'correct', 'corrections': {'rd': ''}},
                       'vlans:1': {'action': 'correct', 'corrections': {'name': 'Primary'}}}
        rows, _ = migrate(InvalidSource(), target, resolutions=resolutions)
        self.assertFalse(any(row['status'] == 'Erro' for row in rows))
        self.assertFalse(target.actions)
        allowed = {row['row_id']: row['status'] for row in rows if row['status'] == 'Planejado'}
        migrate(InvalidSource(), target, dry_run=False, resolutions=resolutions, allowed=allowed)
        self.assertIsNone(target.data['vrfs'][0]['rd'])
        self.assertIn('EXAMPLE_ROUTER-REGION_CORE:1', target.data['vrfs'][0]['description'])
        self.assertEqual(target.data['vlans'][0]['name'], 'Primary')

    def resolutions(self, action="update"):
        return {
            "customers:16": {"candidate": "netbox:37", "action": action,
                             "fields": ["name"] if action == "update" else []},
            "vlans:2": {"candidate": "source:vlans:1", "action": "reuse", "fields": []},
        }

    def test_association_unblocks_dependencies_without_updating_tenant(self):
        target = Target()
        rows, _ = migrate(Source(), target, resolutions=self.resolutions("reuse"))
        self.assertFalse(any(row["status"] == "Erro" for row in rows))
        self.assertEqual(next(row for row in rows if row["row_id"] == "customers:16")["status"], "Associado")
        allowed = {row["row_id"]: row["status"] for row in rows if row["status"] in ("Planejado", "Vincular", "Atualizar")}
        migrate(Source(), target, dry_run=False, resolutions=self.resolutions("reuse"), allowed=allowed)
        self.assertFalse(any(action[0] == "PATCH" for action in target.actions))
        self.assertEqual(len(target.data["vlans"]), 1)
        self.assertEqual(target.data["prefixes"][0]["tenant"], 37)
        self.assertEqual(target.data["ip-addresses"][0]["tenant"], 37)

    def test_update_changes_only_approved_fields(self):
        target = Target()
        rows, _ = migrate(Source(), target, resolutions=self.resolutions())
        customer = next(row for row in rows if row["row_id"] == "customers:16")
        self.assertEqual(customer["status"], "Atualizar")
        self.assertEqual([change["field"] for change in customer["update_changes"]], ["name"])
        self.assertEqual(target.data["tenancy/tenants"][0]["name"], "[EXAMPLE IT]")
        allowed = {row["row_id"]: row["status"] for row in rows if row["status"] in ("Planejado", "Vincular", "Atualizar")}
        approved = {customer["row_id"]: {"target_id": 37, "changes": customer["update_changes"]}}
        migrate(Source(), target, dry_run=False, resolutions=self.resolutions(), allowed=allowed, approved_updates=approved)
        self.assertIn(("PATCH", "tenancy/tenants", {"name": "EXAMPLE IT"}), target.actions)
        self.assertEqual(target.data["tenancy/tenants"][0]["comments"], "Keep this note")

    def test_changed_target_during_execution_requires_review(self):
        target = Target()
        rows, _ = migrate(Source(), target, resolutions=self.resolutions())
        customer = next(row for row in rows if row["row_id"] == "customers:16")
        allowed = {row["row_id"]: row["status"] for row in rows if row["status"] in ("Planejado", "Vincular", "Atualizar")}
        approved = {customer["row_id"]: {"target_id": 37, "changes": customer["update_changes"]}}
        target.data["tenancy/tenants"][0]["name"] = "Unexpected change"
        result, _ = migrate(Source(), target, dry_run=False, resolutions=self.resolutions(), allowed=allowed, approved_updates=approved)
        row = next(row for row in result if row["row_id"] == "customers:16")
        self.assertEqual(row["issue"]["code"], "review_required")
        self.assertFalse(any(action[0] == "PATCH" for action in target.actions))

    def test_update_prefix_with_vlan_created_in_same_migration(self):
        target = Target()
        target.data["prefixes"] = [{"id": 40, "prefix": "10.10.0.0/24", "vrf": None,
                                    "vlan": {"id": 55, "name": "Old VLAN"}, "tenant": None}]
        resolutions = self.resolutions("reuse")
        resolutions["subnets:1"] = {"candidate": "netbox:40", "action": "update", "fields": ["vlan", "tenant"]}
        rows, _ = migrate(Source(), target, resolutions=resolutions)
        prefix = next(row for row in rows if row["row_id"] == "subnets:1")
        self.assertEqual(prefix["status"], "Atualizar")
        allowed = {row["row_id"]: row["status"] for row in rows if row["status"] in ("Planejado", "Vincular", "Atualizar")}
        approved = {prefix["row_id"]: {"target_id": 40, "changes": prefix["update_changes"]}}
        executed, _ = migrate(Source(), target, dry_run=False, resolutions=resolutions, allowed=allowed, approved_updates=approved)
        self.assertEqual(next(row for row in executed if row["row_id"] == "subnets:1")["status"], "Atualizado")
        self.assertEqual(target.data["prefixes"][0]["vlan"], target.data["vlans"][0]["id"])
        self.assertEqual(target.data["prefixes"][0]["tenant"], 37)


if __name__ == "__main__":
    unittest.main()
