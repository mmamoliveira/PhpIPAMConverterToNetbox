import unittest

from migration import ENDPOINTS, migrate


class Source:
    def __init__(self):
        self.data = {
            "customers": [{"id": 1, "title": "Acme"}, {"id": 2, "title": "Beta"}],
            "sections": [],
            "domains": [{"id": 1, "name": "DC"}],
            "vrfs": [
                {"id": 1, "name": "VRF A", "rd": "65000:1", "customer_id": 1},
                {"id": 2, "name": "VRF B", "rd": "65000:2", "customer_id": 2},
            ],
            "vlans": [{"id": 1, "name": "A", "number": 10, "domainId": 1, "customer_id": 1}],
            "subnets": [{"id": 1, "subnet": "10.0.0.0", "mask": 24, "vrfId": 1,
                         "vlanId": 1, "customer_id": 1}],
            "addresses": [{"id": 1, "ip": "10.0.0.1", "subnetId": 1, "customer_id": 1}],
            "tags": [],
        }

    def snapshot(self):
        return self.data


class Target:
    def __init__(self):
        self.data = {endpoint: [] for endpoint in ENDPOINTS.values()}
        self.data["tenancy/tenants"] = [{"id": 10, "name": "Acme", "slug": "acme"}]
        self.data["vlan-groups"] = [{"id": 11, "name": "DC", "slug": "dc"}]
        self.data["vlans"] = [{"id": 12, "name": "A", "vid": 10, "group": {"id": 11}, "tenant": None}]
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


class SelectionTest(unittest.TestCase):
    def test_discarded_objects_never_write_and_dependencies_are_blocked(self):
        source, target, snapshot = Source(), Target(), {}
        migrate(source, target, snapshot=snapshot)
        excluded = {"customers:1", "customers:2", "vlans:1"}
        rows, _ = migrate(None, None, snapshot=snapshot, excluded=excluded)
        plan = {row["row_id"]: row for row in rows}
        self.assertEqual(plan["vrfs:1"]["status"], "Planejado")  # Existing compatible Tenant.
        self.assertEqual(plan["vrfs:2"]["status"], "Bloqueado")
        self.assertEqual(plan["vrfs:2"]["issue"]["dependency"], "customers:2")
        self.assertEqual(plan["subnets:1"]["status"], "Bloqueado")
        self.assertEqual(plan["addresses:1"]["status"], "Bloqueado")
        self.assertEqual(target.actions, [])
        allowed = {row["row_id"]: row["status"] for row in rows if row["status"] in ("Planejado", "Vincular")}
        migrate(source, target, dry_run=False, excluded=excluded, allowed=allowed)
        self.assertEqual([action[:2] for action in target.actions], [("POST", "vrfs")])
        self.assertEqual(target.actions[0][2]["tenant"], 10)

    def test_new_objects_after_review_do_not_write(self):
        source, target = Source(), Target()
        rows, _ = migrate(source, target)
        allowed = {row["row_id"]: row["status"] for row in rows if row["status"] in ("Planejado", "Vincular")}
        source.data["customers"].append({"id": 3, "title": "New customer"})
        rows, _ = migrate(source, target, dry_run=False, allowed=allowed)
        new = next(row for row in rows if row["row_id"] == "customers:3")
        self.assertEqual(new["status"], "Bloqueado")
        self.assertEqual(new["issue"]["code"], "review_required")
        self.assertFalse(any(action[2].get("name") == "New customer" for action in target.actions))


if __name__ == "__main__":
    unittest.main()
