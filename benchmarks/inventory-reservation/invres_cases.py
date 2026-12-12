"""Acceptance test cases derived only from the frozen public BENCHMARK_REQUEST.md contract.

Every test owns a fresh service process, temp SQLite DB and temp clock file (clock starts at T0).
Extra response fields are tolerated; only contract-specified fields are compared.
"""
import os
import tempfile
import time
import unittest
from collections import Counter
from urllib.parse import quote

from invres_harness import (ANY, MAX_BODY, MISSING, NO_BODY, T0, Server, norm, remove_tree,
                            run_concurrently, tally)

EVENT_TYPES = ("item_created", "item_restocked", "reservation_created",
               "reservation_confirmed", "reservation_canceled", "reservation_expired")
NEW = object()


def rp(rid):
    return quote(str(rid), safe="")


def item_view(o):
    if not isinstance(o, dict):
        return {"<not an object>": repr(o)[:200]}
    return {k: o.get(k, MISSING) for k in ("sku", "available", "reserved", "sold")}


def _project_items(items):
    if not isinstance(items, list):
        return items
    return [{"sku": i.get("sku", MISSING), "quantity": i.get("quantity", MISSING)} if isinstance(i, dict) else i
            for i in items]


def res_view(o):
    if not isinstance(o, dict):
        return {"<not an object>": repr(o)[:200]}
    return {"id": o.get("id", MISSING), "status": o.get("status", MISSING),
            "items": _project_items(o.get("items", MISSING)),
            "expires_at": o.get("expires_at", MISSING), "order_id": o.get("order_id", MISSING)}


def order_view(o):
    if not isinstance(o, dict):
        return {"<not an object>": repr(o)[:200]}
    return {"id": o.get("id", MISSING), "reservation_id": o.get("reservation_id", MISSING),
            "items": _project_items(o.get("items", MISSING)), "confirmed_at": o.get("confirmed_at", MISSING)}


def item_list(items):
    return sorted(({"sku": s, "quantity": q} for s, q in items), key=lambda d: d["sku"])


def padded(prefix, suffix, total):
    return prefix + b" " * (total - len(prefix) - len(suffix)) + suffix


class ServiceTestCase(unittest.TestCase):
    group = "misc"
    use_clock = True
    maxDiff = 1500

    def setUp(self):
        self.workdir = tempfile.mkdtemp(prefix="invres-eval-")
        self.addCleanup(remove_tree, self.workdir)
        self.srv = Server(self.workdir, use_clock=self.use_clock)
        self.addCleanup(self.srv.stop)
        self._keyseq = 0
        self.srv.start()

    # ---------- generic ----------
    def req(self, method, path, body=NO_BODY, raw=None, headers=None):
        return self.srv.request(method, path, body=body, raw=raw, headers=headers)

    def clock(self, t):
        self.srv.set_clock(t)

    def key(self):
        self._keyseq += 1
        return f"key-{self._keyseq}"

    def ok(self, resp, status=200, ctx=""):
        p = f"[{ctx}] " if ctx else ""
        if resp.status != status:
            self.fail(f"{p}{resp.label}: expected HTTP {status}, got {resp.status}; body={resp.snippet()}")
        if not isinstance(resp.json, dict):
            self.fail(f"{p}{resp.label}: success body must be exactly one JSON object; body={resp.snippet()}")
        return resp.json

    def err(self, resp, status, code, ctx=""):
        p = f"[{ctx}] " if ctx else ""
        if resp.status != status or resp.error_code != code:
            self.fail(f"{p}{resp.label}: expected HTTP {status} with error.code '{code}', got HTTP "
                      f"{resp.status}; body={resp.snippet()}")
        if not isinstance(resp.json["error"].get("message"), str):
            self.fail(f"{p}{resp.label}: error.message must be a string; body={resp.snippet()}")

    # ---------- items ----------
    def put_item(self, sku, stock):
        j = self.ok(self.req("PUT", f"/items/{sku}", {"stock": stock}), 201, f"create item {sku}")
        self.assertEqual(norm(item_view(j)), {"sku": sku, "available": stock, "reserved": 0, "sold": 0},
                         f"PUT /items/{sku} response")
        return j

    def get_item(self, sku):
        return self.ok(self.req("GET", f"/items/{sku}"), 200, f"get item {sku}")

    def assert_item(self, sku, available, reserved, sold, ctx="", obj=None):
        if obj is None:
            obj = self.get_item(sku)
        self.assertEqual(norm(item_view(obj)),
                         {"sku": sku, "available": available, "reserved": reserved, "sold": sold},
                         f"{ctx}: state of item {sku}" if ctx else f"state of item {sku}")

    def list_items(self):
        j = self.ok(self.req("GET", "/items"))
        items = j.get("items")
        self.assertIsInstance(items, list, "GET /items must return {'items': [...]}")
        return [norm(item_view(i)) for i in items]

    def restock(self, sku, quantity):
        return self.req("POST", f"/items/{sku}/restock", {"quantity": quantity})

    # ---------- reservations ----------
    def reserve(self, items, ttl, key=NEW):
        hdrs = {}
        if key is NEW:
            key = self.key()
        if key is not None:
            hdrs["Idempotency-Key"] = key
        body = {"items": [{"sku": s, "quantity": q} for s, q in items], "ttl_seconds": ttl}
        return self.req("POST", "/reservations", body, headers=hdrs)

    def reserve_body(self, key, body=NO_BODY, raw=None):
        return self.req("POST", "/reservations", body=body, raw=raw, headers={"Idempotency-Key": key})

    def assert_res(self, obj, *, status, items, expires_at, order_id=None, rid=ANY, ctx="reservation"):
        view = res_view(obj)
        got_id = view["id"]
        if not (isinstance(got_id, str) and got_id):
            self.fail(f"{ctx}: reservation id must be a non-empty string; got {got_id!r}")
        got_oid = view["order_id"]
        if order_id is ANY:
            if not (isinstance(got_oid, str) and got_oid):
                self.fail(f"{ctx}: order_id must be a non-empty string; got {got_oid!r}")
            order_id = got_oid
        expected = {"id": got_id if rid is ANY else rid, "status": status, "items": item_list(items),
                    "expires_at": expires_at, "order_id": order_id}
        self.assertEqual(norm(view), expected, ctx)

    def create(self, items, ttl, key=NEW, ctx="create reservation"):
        j = self.ok(self.reserve(items, ttl, key), 201, ctx)
        self.assert_res(j, status="ACTIVE", items=items, expires_at=self.srv.now + ttl, order_id=None, ctx=ctx)
        return j

    def get_res(self, rid):
        return self.ok(self.req("GET", f"/reservations/{rp(rid)}"), 200, "get reservation")

    def confirm(self, rid, raw=None):
        return self.req("POST", f"/reservations/{rp(rid)}/confirm", raw=raw)

    def cancel(self, rid, raw=None):
        return self.req("POST", f"/reservations/{rp(rid)}/cancel", raw=raw)

    # ---------- audit ----------
    def events(self):
        out, after = [], 0
        for _ in range(1000):
            j = self.ok(self.req("GET", f"/audit?after={after}&limit=200"), 200, "audit page")
            evs = j.get("events")
            if not isinstance(evs, list):
                self.fail(f"GET /audit must return an 'events' list; got {evs!r:.200}")
            prev = after
            for e in evs:
                self.check_event(e, prev)
                prev = e["seq"]
            if not evs:
                self.assertEqual(norm(j.get("next_after", MISSING)), after,
                                 "next_after must equal the supplied 'after' when no events are returned")
                return out
            self.assertEqual(norm(j.get("next_after", MISSING)), evs[-1]["seq"],
                             "next_after must equal the last returned seq")
            out.extend(evs)
            after = evs[-1]["seq"]
        self.fail("audit pagination did not terminate")

    def check_event(self, e, prev):
        if not isinstance(e, dict):
            self.fail(f"audit event must be an object; got {e!r:.200}")
        seq = e.get("seq")
        if type(seq) is not int or seq <= prev:
            self.fail(f"audit seq must be a positive integer strictly greater than {prev}; got {seq!r}")
        if e.get("type") not in EVENT_TYPES:
            self.fail(f"unexpected audit event type {e.get('type')!r} (seq {seq})")
        if not (isinstance(e.get("entity_id"), str) and e.get("entity_id")):
            self.fail(f"audit entity_id must be a non-empty string; got {e.get('entity_id')!r}")
        if type(e.get("at")) is not int:
            self.fail(f"audit 'at' must be an integer; got {e.get('at')!r}")

    @staticmethod
    def tuples(events):
        return [(e["type"], e["entity_id"], e["at"]) for e in events]

    @staticmethod
    def proj(events):
        return [(e["seq"], e["type"], e["entity_id"], e["at"]) for e in events]

    def assert_counts(self, expected, events=None, ctx="audit event type counts"):
        if events is None:
            events = self.events()
        c = Counter(e["type"] for e in events)
        self.assertEqual({t: c.get(t, 0) for t in EVENT_TYPES}, {t: expected.get(t, 0) for t in EVENT_TYPES}, ctx)
        return events


# =====================================================================================
class StartupTests(ServiceTestCase):
    group = "startup"

    def test_startup_line_db_autocreate_and_empty_state(self):
        self.assertEqual(self.srv.startup_info.get("host"), "127.0.0.1")
        self.assertEqual(self.list_items(), [], "fresh database must have no items")
        j = self.ok(self.req("GET", "/audit"))
        self.assertEqual(norm([j.get("events", MISSING), j.get("next_after", MISSING)]), [[], 0],
                         "fresh audit log must be empty with next_after 0")
        self.put_item("A", 3)
        self.assertTrue(os.path.isfile(self.srv.db_path), "SQLite database file must be auto-created at --db path")
        self.srv.restart()
        self.assert_item("A", 3, 0, 0, "after restart")


class DefaultClockTests(ServiceTestCase):
    group = "startup"
    use_clock = False

    def test_default_clock_is_unix_seconds(self):
        before = int(time.time())
        self.put_item("A", 5)
        j = self.ok(self.reserve([("A", 1)], 1000), 201)
        after = int(time.time())
        exp = j.get("expires_at")
        self.assertIs(type(exp), int, "expires_at must be an integer")
        self.assertTrue(before <= exp - 1000 <= after,
                        f"without --clock-file, now must be floor(time.time()); expires_at-ttl={exp - 1000} "
                        f"not within [{before}, {after}]")
        for e in self.events():
            self.assertTrue(before <= e["at"] <= after, f"audit 'at' {e['at']} not within [{before}, {after}]")


# =====================================================================================
class ValidationTests(ServiceTestCase):
    group = "validation"

    def test_routing_404_405_and_missing_resources(self):
        self.put_item("A", 5)
        for method, path in [("GET", "/"), ("GET", "/nope"), ("GET", "/items/A/extra"),
                             ("POST", "/items/A/restock/extra"), ("GET", "/reservations/abc/confirm/extra"),
                             ("GET", "/audit/extra"), ("GET", "/orders/abc/extra")]:
            self.err(self.req(method, path), 404, "not_found", "unknown path")
        for method, path in [("DELETE", "/items/A"), ("POST", "/items/A"), ("POST", "/items"),
                             ("DELETE", "/items"), ("GET", "/items/A/restock"), ("GET", "/reservations"),
                             ("PUT", "/reservations"), ("DELETE", "/reservations/abc"),
                             ("PUT", "/reservations/abc"), ("GET", "/reservations/abc/confirm"),
                             ("GET", "/reservations/abc/cancel"), ("PUT", "/orders/abc"), ("POST", "/audit")]:
            self.err(self.req(method, path), 405, "method_not_allowed", "wrong method on known shape")
        self.err(self.req("GET", "/items/MISSING"), 404, "not_found", "nonexistent SKU")
        self.err(self.restock("MISSING", 1), 404, "not_found", "restock nonexistent SKU")
        self.err(self.req("GET", "/reservations/no-such-id"), 404, "not_found", "nonexistent reservation")
        self.err(self.confirm("no-such-id"), 404, "not_found", "confirm nonexistent reservation")
        self.err(self.cancel("no-such-id"), 404, "not_found", "cancel nonexistent reservation")
        self.err(self.req("GET", "/orders/no-such-id"), 404, "not_found", "nonexistent order")
        self.assert_item("A", 5, 0, 0)
        self.assertEqual([i["sku"] for i in self.list_items()], ["A"])
        self.assertEqual(self.tuples(self.events()), [("item_created", "A", T0)],
                         "rejected requests must not add audit events")

    def test_put_item_rejects_invalid_bodies(self):
        for ctx, v in [("true", True), ("false", False), ("1.0", 1.0), ("2.5", 2.5), ('"5"', "5"),
                       ("null", None), ("-1", -1), ("1000001", 1000001), ("[]", []), ("{}", {})]:
            self.err(self.req("PUT", "/items/A", {"stock": v}), 400, "invalid_request", f"stock={ctx}")
        for ctx, raw in [("exponent float", b'{"stock": 1e3}'), ("empty object", b"{}"),
                         ("unknown field", b'{"stock": 1, "extra": 1}'), ("wrong-case field", b'{"Stock": 1}'),
                         ("array body", b"[1]"), ("number body", b"5"), ("null body", b"null"),
                         ("string body", b'"x"'), ("truncated JSON", b'{"stock":'),
                         ("trailing data", b'{"stock": 1} {"stock": 2}'), ("empty body", b""),
                         ("invalid UTF-8", b'{"stock": 1, "\xff": 1}')]:
            self.err(self.req("PUT", "/items/A", raw=raw), 400, "invalid_request", ctx)
        self.err(self.req("GET", "/items/A"), 404, "not_found", "item must not exist after rejected creates")
        self.assertEqual(self.events(), [], "rejected creates must not add audit events")
        self.put_item("A", 0)
        self.assert_item("A", 0, 0, 0)

    def test_nan_and_infinity_rejected(self):
        self.put_item("A", 5)
        for raw in [b'{"stock": NaN}', b'{"stock": Infinity}', b'{"stock": -Infinity}']:
            self.err(self.req("PUT", "/items/N1", raw=raw), 400, "invalid_request", raw.decode())
        for raw in [b'{"quantity": NaN}', b'{"quantity": Infinity}']:
            self.err(self.req("POST", "/items/A/restock", raw=raw), 400, "invalid_request", raw.decode())
        for raw in [b'{"items":[{"sku":"A","quantity":Infinity}],"ttl_seconds":60}',
                    b'{"items":[{"sku":"A","quantity":-Infinity}],"ttl_seconds":60}',
                    b'{"items":[{"sku":"A","quantity":1}],"ttl_seconds":NaN}']:
            self.err(self.reserve_body("nan-key", raw=raw), 400, "invalid_request", raw.decode())
        self.err(self.req("GET", "/items/N1"), 404, "not_found")
        self.assert_item("A", 5, 0, 0)
        self.assertEqual(self.tuples(self.events()), [("item_created", "A", T0)])
        self.create([("A", 1)], 60, key="nan-key", ctx="key must not be bound by rejected requests")

    def test_sku_format_enforced(self):
        for sku in ["A" * 33, "bad.sku", "bad@sku", "bad~sku", "bad+sku", "bad,sku"]:
            self.err(self.req("PUT", f"/items/{sku}", {"stock": 1}), 400, "invalid_request", f"PUT sku={sku}")
            self.err(self.req("GET", f"/items/{sku}"), 400, "invalid_request", f"GET sku={sku}")
            self.err(self.restock(sku, 1), 400, "invalid_request", f"restock sku={sku}")
        for sku in ["A" * 33, "bad.sku"]:
            self.err(self.reserve([(sku, 1)], 60), 400, "invalid_request", f"reservation sku={sku}")
        self.put_item("A" * 32, 1)
        self.put_item("a-Z_09", 2)
        self.assertEqual(self.list_items(),
                         [{"sku": "A" * 32, "available": 1, "reserved": 0, "sold": 0},
                          {"sku": "a-Z_09", "available": 2, "reserved": 0, "sold": 0}])

    def test_reservation_rejects_malformed_structure_without_binding_key(self):
        self.put_item("A", 10)
        self.put_item("B", 10)
        good = {"sku": "A", "quantity": 1}
        cases = [
            ("empty object", {}),
            ("missing ttl_seconds", {"items": [good]}),
            ("missing items", {"ttl_seconds": 60}),
            ("empty items", {"items": [], "ttl_seconds": 60}),
            ("items is object", {"items": good, "ttl_seconds": 60}),
            ("items is null", {"items": None, "ttl_seconds": 60}),
            ("item is string", {"items": ["A"], "ttl_seconds": 60}),
            ("item missing quantity", {"items": [{"sku": "A"}], "ttl_seconds": 60}),
            ("item missing sku", {"items": [{"quantity": 1}], "ttl_seconds": 60}),
            ("sku not string", {"items": [{"sku": 5, "quantity": 1}], "ttl_seconds": 60}),
            ("invalid sku", {"items": [{"sku": "bad.sku", "quantity": 1}], "ttl_seconds": 60}),
            ("duplicate sku", {"items": [good, {"sku": "A", "quantity": 2}], "ttl_seconds": 60}),
            ("duplicate sku among others",
             {"items": [{"sku": "B", "quantity": 1}, good, {"sku": "A", "quantity": 1}], "ttl_seconds": 60}),
            ("unknown top-level field", {"items": [good], "ttl_seconds": 60, "note": "x"}),
            ("unknown item field", {"items": [{"sku": "A", "quantity": 1, "price": 3}], "ttl_seconds": 60}),
            ("unknown field in second item",
             {"items": [good, {"sku": "B", "quantity": 1, "meta": {}}], "ttl_seconds": 60}),
        ]
        for ctx, body in cases:
            self.err(self.reserve_body("struct-key", body=body), 400, "invalid_request", ctx)
        for ctx, raw in [("array body", b'[{"sku":"A","quantity":1}]'), ("invalid JSON", b'{"items": [}'),
                         ("empty body", b""), ("null body", b"null")]:
            self.err(self.reserve_body("struct-key", raw=raw), 400, "invalid_request", ctx)
        self.assert_item("A", 10, 0, 0)
        self.assert_item("B", 10, 0, 0)
        self.assert_counts({"item_created": 2})
        self.create([("A", 1)], 60, key="struct-key", ctx="key must not be bound by invalid requests")

    def test_reservation_rejects_bad_numbers_and_accepts_bounds(self):
        self.put_item("A", 1000000)
        for ctx, q in [("0", 0), ("-1", -1), ("1000001", 1000001), ("true", True), ("false", False),
                       ("1.0", 1.0), ("1.5", 1.5), ('"1"', "1"), ("null", None), ("[1]", [1])]:
            body = {"items": [{"sku": "A", "quantity": q}], "ttl_seconds": 60}
            self.err(self.reserve_body(self.key(), body=body), 400, "invalid_request", f"quantity={ctx}")
        for ctx, t in [("0", 0), ("-1", -1), ("86401", 86401), ("true", True), ("1.0", 1.0),
                       ('"60"', "60"), ("null", None)]:
            body = {"items": [{"sku": "A", "quantity": 1}], "ttl_seconds": t}
            self.err(self.reserve_body(self.key(), body=body), 400, "invalid_request", f"ttl_seconds={ctx}")
        for raw in [b'{"items":[{"sku":"A","quantity":1e0}],"ttl_seconds":60}',
                    b'{"items":[{"sku":"A","quantity":1}],"ttl_seconds":6e1}']:
            self.err(self.reserve_body(self.key(), raw=raw), 400, "invalid_request", raw.decode())
        self.assert_item("A", 1000000, 0, 0, "after rejected reservations")
        self.assert_counts({"item_created": 1})
        self.create([("A", 1000000)], 86400, ctx="quantity=1000000 ttl=86400 must be accepted")
        self.put_item("B", 1)
        self.create([("B", 1)], 1, ctx="ttl_seconds=1 must be accepted")
        self.assert_item("A", 0, 1000000, 0)
        self.assert_item("B", 0, 1, 0)

    def test_reservation_item_count_limit(self):
        skus = [f"S{i:03d}" for i in range(101)]
        for s in skus:
            self.put_item(s, 1)
        self.err(self.reserve([(s, 1) for s in skus], 60), 400, "invalid_request", "101 items")
        self.assert_item("S000", 1, 0, 0, "after rejected 101-item reservation")
        items = [(s, 1) for s in reversed(skus[:100])]
        j = self.create(items, 60, ctx="100 items (given in reverse order) must be accepted with sorted items")
        self.assert_res(self.get_res(j["id"]), status="ACTIVE", items=items, expires_at=T0 + 60, rid=j["id"])
        self.assert_item("S000", 0, 1, 0)
        self.assert_item("S099", 0, 1, 0)
        self.assert_item("S100", 1, 0, 0)
        self.assert_counts({"item_created": 101, "reservation_created": 1})

    def test_idempotency_key_header_format(self):
        self.put_item("A", 10)
        for ctx, key in [("missing", None), ("empty", ""), ("129 chars", "a" * 129), ("dot", "bad.key"),
                         ("slash", "bad/key"), ("space", "bad key"), ("colon", "bad:key")]:
            self.err(self.reserve([("A", 1)], 60, key=key), 400, "invalid_request", f"Idempotency-Key {ctx}")
        self.assert_item("A", 10, 0, 0)
        self.create([("A", 1)], 60, key="a" * 128, ctx="128-char key")
        self.create([("A", 1)], 60, key="Az09_-", ctx="key with all allowed character classes")
        self.assert_item("A", 8, 2, 0)
        self.assert_counts({"item_created": 1, "reservation_created": 2})

    def test_confirm_cancel_accept_only_empty_or_empty_object(self):
        self.put_item("A", 10)
        rids = [self.create([("A", 1)], 600)["id"] for _ in range(4)]
        bad = [b'{"x":1}', b'{"reason":"x"}', b'{"a":{}}', b"[]", b"null", b'"s"', b"1", b"true", b"{", b"{}{}"]
        for raw in bad:
            self.err(self.confirm(rids[0], raw=raw), 400, "invalid_request", f"confirm body {raw.decode()}")
            self.err(self.cancel(rids[0], raw=raw), 400, "invalid_request", f"cancel body {raw.decode()}")
        self.assert_res(self.get_res(rids[0]), status="ACTIVE", items=[("A", 1)], expires_at=T0 + 600,
                        rid=rids[0], ctx="reservation after rejected actions")
        self.assert_item("A", 6, 4, 0)
        self.assert_counts({"item_created": 1, "reservation_created": 4})
        self.assert_res(self.ok(self.confirm(rids[0], raw=b"{}")), status="CONFIRMED", items=[("A", 1)],
                        expires_at=T0 + 600, order_id=ANY, rid=rids[0], ctx="confirm with {}")
        self.assert_res(self.ok(self.cancel(rids[1], raw=b"")), status="CANCELED", items=[("A", 1)],
                        expires_at=T0 + 600, rid=rids[1], ctx="cancel with empty body")
        self.assert_res(self.ok(self.confirm(rids[2], raw=b"")), status="CONFIRMED", items=[("A", 1)],
                        expires_at=T0 + 600, order_id=ANY, rid=rids[2], ctx="confirm with empty body")
        self.assert_res(self.ok(self.cancel(rids[3], raw=b"{}")), status="CANCELED", items=[("A", 1)],
                        expires_at=T0 + 600, rid=rids[3], ctx="cancel with {}")
        self.assert_item("A", 8, 0, 2)

    def test_audit_query_validation(self):
        self.put_item("A", 1)
        for q in ["after=-1", "after=abc", "after=1.5", "after=1e2", "limit=0", "limit=201", "limit=abc",
                  "limit=-3", "limit=2.0"]:
            self.err(self.req("GET", f"/audit?{q}"), 400, "invalid_request", q)
        for q in ["limit=200", "limit=1", "after=0", "after=0&limit=1"]:
            j = self.ok(self.req("GET", f"/audit?{q}"), 200, q)
            evs = j.get("events")
            self.assertIsInstance(evs, list, q)
            self.assertEqual([(e.get("type"), e.get("entity_id")) for e in evs], [("item_created", "A")], q)

    def test_payload_size_cap(self):
        over = padded(b'{"stock": 5', b"}", MAX_BODY + 1)
        r = self.srv.request_oversized("PUT", "/items/BIG", over)
        self.err(r, 413, "too_large", "PUT body of 1,048,577 bytes")
        self.err(self.req("GET", "/items/BIG"), 404, "not_found", "oversized create must not create item")
        exact = padded(b'{"stock": 5', b"}", MAX_BODY)
        self.ok(self.req("PUT", "/items/EXACT", raw=exact), 201, "body of exactly 1,048,576 bytes")
        self.assert_item("EXACT", 5, 0, 0)
        over_res = padded(b'{"items":[{"sku":"EXACT","quantity":1}],"ttl_seconds":60', b"}", MAX_BODY + 1)
        r = self.srv.request_oversized("POST", "/reservations", over_res, headers={"Idempotency-Key": "big-key"})
        self.err(r, 413, "too_large", "reservation body of 1,048,577 bytes")
        self.assert_item("EXACT", 5, 0, 0, "after oversized reservation")
        self.create([("EXACT", 1)], 60, key="big-key", ctx="key must not be bound by 413 request")
        self.assert_counts({"item_created": 1, "reservation_created": 1})


# =====================================================================================
class InventoryTests(ServiceTestCase):
    group = "inventory"

    def test_create_get_and_duplicate_conflict(self):
        self.put_item("Widget-1", 7)
        self.assert_item("Widget-1", 7, 0, 0, "GET after create")
        self.put_item("Zero", 0)
        self.put_item("Max", 1000000)
        self.err(self.req("PUT", "/items/Widget-1", {"stock": 99}), 409, "conflict", "duplicate SKU")
        self.assert_item("Widget-1", 7, 0, 0, "duplicate create must not replace")
        r = self.create([("Widget-1", 2)], 60)
        self.err(self.req("PUT", "/items/Widget-1", {"stock": 0}), 409, "conflict", "duplicate SKU with reservations")
        self.assert_item("Widget-1", 5, 2, 0)
        self.assertEqual(self.tuples(self.events()),
                         [("item_created", "Widget-1", T0), ("item_created", "Zero", T0),
                          ("item_created", "Max", T0), ("reservation_created", r["id"], T0)])

    def test_restock_adds_available_only(self):
        self.put_item("A", 5)
        r = self.create([("A", 3)], 600)
        self.clock(T0 + 5)
        self.assert_item("A", 6, 3, 0, "restock response", obj=self.ok(self.restock("A", 4)))
        self.assert_item("A", 6, 3, 0, "GET after restock")
        self.ok(self.confirm(r["id"]))
        self.assert_item("A", 6, 0, 3)
        self.clock(T0 + 6)
        self.assert_item("A", 7, 0, 3, "second restock response", obj=self.ok(self.restock("A", 1)))
        self.assertEqual(self.tuples(self.events()),
                         [("item_created", "A", T0), ("reservation_created", r["id"], T0),
                          ("item_restocked", "A", T0 + 5), ("reservation_confirmed", r["id"], T0 + 5),
                          ("item_restocked", "A", T0 + 6)])

    def test_restock_validation_and_upper_bound(self):
        self.put_item("A", 5)
        for ctx, q in [("0", 0), ("-1", -1), ("1000001", 1000001), ("true", True), ("1.0", 1.0),
                       ('"1"', "1"), ("null", None)]:
            self.err(self.restock("A", q), 400, "invalid_request", f"quantity={ctx}")
        for ctx, raw in [("empty object", b"{}"), ("unknown field", b'{"quantity": 1, "x": 1}'),
                         ("array body", b"[]"), ("invalid JSON", b'{"quantity": '), ("empty body", b""),
                         ("exponent float", b'{"quantity": 1e1}')]:
            self.err(self.req("POST", "/items/A/restock", raw=raw), 400, "invalid_request", ctx)
        self.assert_item("A", 5, 0, 0, "after rejected restocks")
        self.assert_item("A", 1000005, 0, 0, "restock 1000000", obj=self.ok(self.restock("A", 1000000)))
        self.assert_item("A", 1000006, 0, 0, "restock 1", obj=self.ok(self.restock("A", 1)))
        self.assert_counts({"item_created": 1, "item_restocked": 2})

    def test_list_items_sorted_by_sku(self):
        self.assertEqual(self.list_items(), [])
        skus = ["b", "A", "_x", "a", "9", "-z", "Z", "B10", "B2", "a_"]
        for i, s in enumerate(skus):
            self.put_item(s, i + 1)
        self.create([("b", 1)], 60)
        expected = []
        for s in sorted(skus):
            stock = skus.index(s) + 1
            expected.append({"sku": s, "available": stock - (1 if s == "b" else 0),
                             "reserved": 1 if s == "b" else 0, "sold": 0})
        self.assertEqual(self.list_items(), expected, "GET /items must list all items sorted by sku")

    def test_cumulative_totals_exceed_one_million(self):
        self.put_item("A", 1000000)
        self.ok(self.restock("A", 1000000))
        self.assert_item("A", 3000000, 0, 0, obj=self.ok(self.restock("A", 1000000)))
        r1 = self.create([("A", 1000000)], 600)
        self.create([("A", 1000000)], 600)
        self.assert_item("A", 1000000, 2000000, 0)
        self.ok(self.confirm(r1["id"]))
        self.assert_item("A", 1000000, 1000000, 1000000)
        self.ok(self.restock("A", 1000000))
        self.create([("A", 1000000)], 600)
        self.assert_item("A", 1000000, 2000000, 1000000)

    def test_conservation_invariant_across_lifecycle(self):
        totals = {"A": 10, "B": 4}
        self.put_item("A", 10)
        self.put_item("B", 4)

        def check(a, b, ctx):
            for sku, exp in (("A", a), ("B", b)):
                obj = self.get_item(sku)
                self.assert_item(sku, *exp, ctx=ctx, obj=obj)
                self.assertEqual(sum(exp), totals[sku], f"{ctx}: conservation for {sku}")
            listed = {i["sku"]: i for i in self.list_items()}
            self.assertEqual(listed, {"A": {"sku": "A", "available": a[0], "reserved": a[1], "sold": a[2]},
                                      "B": {"sku": "B", "available": b[0], "reserved": b[1], "sold": b[2]}},
                             f"{ctx}: GET /items consistent with item reads")

        r1 = self.create([("A", 3), ("B", 1)], 100)
        r2 = self.create([("A", 2)], 10)
        r3 = self.create([("B", 3)], 100)
        check((5, 5, 0), (0, 4, 0), "after three reservations")
        self.err(self.reserve([("A", 1), ("B", 1)], 100), 409, "insufficient_stock")
        check((5, 5, 0), (0, 4, 0), "after insufficient multi-SKU reservation")
        self.ok(self.confirm(r1["id"]))
        check((5, 2, 3), (0, 3, 1), "after confirm")
        self.ok(self.restock("B", 2))
        totals["B"] += 2
        check((5, 2, 3), (2, 3, 1), "after restock")
        self.ok(self.cancel(r3["id"]))
        check((5, 2, 3), (5, 0, 1), "after cancel")
        self.clock(T0 + 10)
        check((7, 0, 3), (5, 0, 1), "after expiry of 2xA")
        self.assertEqual(self.get_res(r2["id"]).get("status"), "EXPIRED")
        self.create([("A", 7), ("B", 5)], 50)
        check((0, 7, 3), (0, 5, 1), "after reserving everything")


# =====================================================================================
class ReservationTests(ServiceTestCase):
    group = "reservations"

    def test_create_reservation_representation(self):
        self.put_item("A", 10)
        self.put_item("B", 5)
        self.clock(T0 + 100)
        j = self.create([("B", 2), ("A", 3)], 60, ctx="201 response with sorted items")
        self.assert_res(self.get_res(j["id"]), status="ACTIVE", items=[("A", 3), ("B", 2)],
                        expires_at=T0 + 160, rid=j["id"], ctx="GET reservation")
        self.assert_item("A", 7, 3, 0)
        self.assert_item("B", 3, 2, 0)
        self.assertEqual(self.tuples(self.events())[-1], ("reservation_created", j["id"], T0 + 100))

    def test_multi_sku_insufficient_is_all_or_nothing_and_key_unbound(self):
        self.put_item("A", 5)
        self.put_item("B", 1)
        self.put_item("C", 1)
        self.err(self.reserve([("C", 1), ("B", 2), ("A", 3)], 60, key="multi-key"), 409, "insufficient_stock")
        for sku, stock in (("A", 5), ("B", 1), ("C", 1)):
            self.assert_item(sku, stock, 0, 0, "after failed multi-SKU reservation")
        self.assert_counts({"item_created": 3})
        self.create([("C", 1), ("B", 1), ("A", 3)], 60, key="multi-key",
                    ctx="same key with satisfiable payload after insufficient_stock")
        self.assert_item("A", 2, 3, 0)
        self.assert_item("B", 0, 1, 0)
        self.assert_item("C", 0, 1, 0)

    def test_multi_sku_missing_sku_is_404_and_key_unbound(self):
        self.put_item("A", 5)
        self.put_item("B", 5)
        self.err(self.reserve([("A", 2), ("NOPE", 1), ("B", 1)], 60, key="miss-key"), 404, "not_found")
        self.err(self.reserve([("NOPE", 1)], 60, key="miss-key"), 404, "not_found")
        self.assert_item("A", 5, 0, 0)
        self.assert_item("B", 5, 0, 0)
        self.err(self.req("GET", "/items/NOPE"), 404, "not_found")
        self.assert_counts({"item_created": 2})
        self.create([("A", 2), ("B", 1)], 60, key="miss-key", ctx="same key after 404")
        self.assert_item("A", 3, 2, 0)
        self.assert_item("B", 4, 1, 0)

    def test_exact_availability_boundary_and_distinct_ids(self):
        self.put_item("A", 4)
        r1 = self.create([("A", 4)], 60, ctx="reserve exactly available")
        self.assert_item("A", 0, 4, 0)
        self.err(self.reserve([("A", 1)], 60), 409, "insufficient_stock")
        self.ok(self.cancel(r1["id"]))
        r2 = self.create([("A", 4)], 60, ctx="reserve again after cancel")
        self.put_item("B", 3)
        r3 = self.create([("B", 1)], 60)
        r4 = self.create([("B", 1)], 60)
        ids = [r1["id"], r2["id"], r3["id"], r4["id"]]
        self.assertEqual(len(set(ids)), 4, f"reservation ids must be distinct: {ids}")
        for rid in ids:
            self.assertEqual(self.get_res(rid).get("id"), rid)
        self.assert_item("A", 0, 4, 0)
        self.assert_item("B", 1, 2, 0)


# =====================================================================================
class IdempotencyTests(ServiceTestCase):
    group = "idempotency"

    def test_replay_same_payload_any_item_order(self):
        self.put_item("A", 10)
        self.put_item("B", 10)
        j = self.create([("A", 1), ("B", 2)], 100, key="K")
        self.clock(T0 + 50)
        for ctx, items in (("same order", [("A", 1), ("B", 2)]), ("reversed order", [("B", 2), ("A", 1)])):
            r = self.ok(self.reserve(items, 100, key="K"), 200, f"replay {ctx}")
            self.assert_res(r, status="ACTIVE", items=items, expires_at=T0 + 100, rid=j["id"],
                            ctx=f"replay {ctx} keeps id and original expires_at")
        self.assert_item("A", 9, 1, 0)
        self.assert_item("B", 8, 2, 0)
        self.assert_counts({"item_created": 2, "reservation_created": 1})

    def test_different_ttl_conflicts(self):
        self.put_item("A", 10)
        j = self.create([("A", 2)], 30, key="K")
        self.err(self.reserve([("A", 2)], 31, key="K"), 409, "conflict", "same items, ttl 31")
        self.err(self.reserve([("A", 2)], 29, key="K"), 409, "conflict", "same items, ttl 29")
        self.assert_item("A", 8, 2, 0)
        self.assert_res(self.ok(self.reserve([("A", 2)], 30, key="K"), 200), status="ACTIVE", items=[("A", 2)],
                        expires_at=T0 + 30, rid=j["id"])
        self.assert_counts({"item_created": 1, "reservation_created": 1})

    def test_different_items_conflict_even_for_missing_sku(self):
        self.put_item("A", 10)
        self.put_item("B", 10)
        j = self.create([("A", 2)], 60, key="K")
        for ctx, items in [("quantity differs", [("A", 3)]), ("extra item", [("A", 2), ("B", 1)]),
                           ("other sku", [("B", 2)]), ("extra nonexistent sku", [("A", 2), ("GHOST", 1)]),
                           ("only nonexistent sku", [("GHOST", 2)]), ("would be insufficient", [("A", 999)])]:
            self.err(self.reserve(items, 60, key="K"), 409, "conflict", ctx)
        self.assert_item("A", 8, 2, 0)
        self.assert_item("B", 10, 0, 0)
        self.err(self.req("GET", "/items/GHOST"), 404, "not_found")
        other = self.create([("A", 2)], 60, key="K2", ctx="different key with same payload is a new reservation")
        self.assertNotEqual(other["id"], j["id"])
        self.assert_counts({"item_created": 2, "reservation_created": 2})

    def test_syntactic_validation_precedes_key_lookup(self):
        self.put_item("A", 10)
        j = self.create([("A", 2)], 60, key="K")
        cases = [("quantity 0", {"items": [{"sku": "A", "quantity": 0}], "ttl_seconds": 60}),
                 ("unknown field", {"items": [{"sku": "A", "quantity": 2}], "ttl_seconds": 60, "x": 1}),
                 ("ttl 0", {"items": [{"sku": "A", "quantity": 2}], "ttl_seconds": 0}),
                 ("bool quantity", {"items": [{"sku": "A", "quantity": True}], "ttl_seconds": 60}),
                 ("invalid sku", {"items": [{"sku": "bad.sku", "quantity": 2}], "ttl_seconds": 60})]
        for ctx, body in cases:
            self.err(self.reserve_body("K", body=body), 400, "invalid_request", f"bound key + {ctx}")
        self.err(self.reserve_body("K", raw=b'{"items": ['), 400, "invalid_request", "bound key + invalid JSON")
        self.assert_res(self.ok(self.reserve([("A", 2)], 60, key="K"), 200), status="ACTIVE", items=[("A", 2)],
                        expires_at=T0 + 60, rid=j["id"])
        self.assert_item("A", 8, 2, 0)
        self.assert_counts({"item_created": 1, "reservation_created": 1})

    def test_replay_reflects_confirmed_state(self):
        self.put_item("A", 10)
        j = self.create([("A", 2)], 100, key="K")
        self.clock(T0 + 5)
        c = self.ok(self.confirm(j["id"]))
        oid = c.get("order_id")
        self.assert_res(c, status="CONFIRMED", items=[("A", 2)], expires_at=T0 + 100, order_id=ANY, rid=j["id"])
        for t in (T0 + 6, T0 + 200):
            self.clock(t)
            self.assert_res(self.ok(self.reserve([("A", 2)], 100, key="K"), 200), status="CONFIRMED",
                            items=[("A", 2)], expires_at=T0 + 100, order_id=oid, rid=j["id"],
                            ctx=f"replay at T0+{t - T0} after confirm")
        self.assert_item("A", 8, 0, 2)
        self.assert_counts({"item_created": 1, "reservation_created": 1, "reservation_confirmed": 1})

    def test_replay_reflects_canceled_state(self):
        self.put_item("A", 10)
        j = self.create([("A", 2)], 100, key="K")
        self.ok(self.cancel(j["id"]))
        for t in (T0 + 1, T0 + 200):
            self.clock(t)
            self.assert_res(self.ok(self.reserve([("A", 2)], 100, key="K"), 200), status="CANCELED",
                            items=[("A", 2)], expires_at=T0 + 100, order_id=None, rid=j["id"],
                            ctx=f"replay at T0+{t - T0} after cancel")
            self.assert_item("A", 10, 0, 0, "replay must never acquire stock again")
        self.assert_counts({"item_created": 1, "reservation_created": 1, "reservation_canceled": 1})

    def test_replay_reflects_expired_state(self):
        self.put_item("A", 10)
        j = self.create([("A", 4)], 10, key="K")
        self.clock(T0 + 10)
        for n in (1, 2):
            self.assert_res(self.ok(self.reserve([("A", 4)], 10, key="K"), 200), status="EXPIRED",
                            items=[("A", 4)], expires_at=T0 + 10, order_id=None, rid=j["id"],
                            ctx=f"replay #{n} after expiry")
            self.assert_item("A", 10, 0, 0)
        self.err(self.reserve([("A", 3)], 10, key="K"), 409, "conflict", "different payload after expiry")
        self.assert_counts({"item_created": 1, "reservation_created": 1, "reservation_expired": 1})

    def test_idempotency_survives_restart(self):
        self.put_item("A", 10)
        r1 = self.create([("A", 2)], 100, key="K1")
        r2 = self.create([("A", 3)], 100, key="K2")
        o2 = self.ok(self.confirm(r2["id"])).get("order_id")
        r3 = self.create([("A", 1)], 100, key="K3")
        self.ok(self.cancel(r3["id"]))
        self.srv.restart()
        self.assert_res(self.ok(self.reserve([("A", 2)], 100, key="K1"), 200), status="ACTIVE", items=[("A", 2)],
                        expires_at=T0 + 100, rid=r1["id"], ctx="K1 replay after restart")
        self.assert_res(self.ok(self.reserve([("A", 3)], 100, key="K2"), 200), status="CONFIRMED",
                        items=[("A", 3)], expires_at=T0 + 100, order_id=o2, rid=r2["id"], ctx="K2 after restart")
        self.assert_res(self.ok(self.reserve([("A", 1)], 100, key="K3"), 200), status="CANCELED",
                        items=[("A", 1)], expires_at=T0 + 100, rid=r3["id"], ctx="K3 after restart")
        self.err(self.reserve([("A", 5)], 100, key="K1"), 409, "conflict", "K1 different payload after restart")
        self.assertEqual(order_view(self.ok(self.req("GET", f"/orders/{rp(o2)}")))["reservation_id"], r2["id"])
        self.assert_item("A", 5, 2, 3)
        self.srv.stop()
        self.clock(T0 + 100)
        self.srv.start()
        self.assert_res(self.ok(self.reserve([("A", 2)], 100, key="K1"), 200), status="EXPIRED", items=[("A", 2)],
                        expires_at=T0 + 100, rid=r1["id"], ctx="K1 replay after restart past expiry")
        self.assert_item("A", 7, 0, 3)
        self.assert_counts({"item_created": 1, "reservation_created": 3, "reservation_confirmed": 1,
                            "reservation_canceled": 1, "reservation_expired": 1})


# =====================================================================================
class LifecycleTests(ServiceTestCase):
    group = "lifecycle"

    def test_confirm_creates_exactly_one_order(self):
        self.put_item("A", 10)
        self.put_item("B", 10)
        j = self.create([("B", 1), ("A", 2)], 60)
        self.clock(T0 + 7)
        c = self.ok(self.confirm(j["id"]))
        self.assert_res(c, status="CONFIRMED", items=[("A", 2), ("B", 1)], expires_at=T0 + 60, order_id=ANY,
                        rid=j["id"], ctx="confirm response")
        oid = c["order_id"]
        self.assert_res(self.get_res(j["id"]), status="CONFIRMED", items=[("A", 2), ("B", 1)],
                        expires_at=T0 + 60, order_id=oid, rid=j["id"], ctx="GET after confirm")
        order = self.ok(self.req("GET", f"/orders/{rp(oid)}"))
        self.assertEqual(norm(order_view(order)),
                         {"id": oid, "reservation_id": j["id"], "items": item_list([("A", 2), ("B", 1)]),
                          "confirmed_at": T0 + 7}, "GET /orders/{order_id}")
        self.assert_item("A", 8, 0, 2)
        self.assert_item("B", 9, 0, 1)
        self.assertEqual(self.tuples(self.events()),
                         [("item_created", "A", T0), ("item_created", "B", T0),
                          ("reservation_created", j["id"], T0), ("reservation_confirmed", j["id"], T0 + 7)])

    def test_confirm_replay_returns_same_order(self):
        self.put_item("A", 10)
        j = self.create([("A", 3)], 50)
        self.clock(T0 + 1)
        oid = self.ok(self.confirm(j["id"])).get("order_id")
        for t in (T0 + 2, T0 + 60):
            self.clock(t)
            self.assert_res(self.ok(self.confirm(j["id"])), status="CONFIRMED", items=[("A", 3)],
                            expires_at=T0 + 50, order_id=oid, rid=j["id"], ctx=f"confirm replay at T0+{t - T0}")
        self.assertEqual(self.get_res(j["id"]).get("status"), "CONFIRMED",
                         "confirmed reservation must not expire")
        self.assertEqual(norm(order_view(self.ok(self.req("GET", f"/orders/{rp(oid)}")))["confirmed_at"]), T0 + 1)
        self.assert_item("A", 7, 0, 3)
        self.assert_counts({"item_created": 1, "reservation_created": 1, "reservation_confirmed": 1})

    def test_cancel_releases_stock_and_replay_is_noop(self):
        self.put_item("A", 10)
        self.put_item("B", 5)
        j = self.create([("A", 3), ("B", 5)], 50)
        self.clock(T0 + 3)
        self.assert_res(self.ok(self.cancel(j["id"])), status="CANCELED", items=[("A", 3), ("B", 5)],
                        expires_at=T0 + 50, order_id=None, rid=j["id"], ctx="cancel response")
        self.assert_item("A", 10, 0, 0)
        self.assert_item("B", 5, 0, 0)
        for t in (T0 + 4, T0 + 60):
            self.clock(t)
            self.assert_res(self.ok(self.cancel(j["id"])), status="CANCELED", items=[("A", 3), ("B", 5)],
                            expires_at=T0 + 50, order_id=None, rid=j["id"], ctx=f"cancel replay at T0+{t - T0}")
        self.assert_item("A", 10, 0, 0)
        self.assert_item("B", 5, 0, 0)
        evs = self.assert_counts({"item_created": 2, "reservation_created": 1, "reservation_canceled": 1})
        self.assertEqual(self.tuples(evs)[-1], ("reservation_canceled", j["id"], T0 + 3))

    def test_terminal_state_transitions_conflict(self):
        self.put_item("A", 10)
        r1 = self.create([("A", 1)], 600)
        r2 = self.create([("A", 2)], 600)
        oid = self.ok(self.confirm(r1["id"])).get("order_id")
        self.ok(self.cancel(r2["id"]))
        before = self.events()
        self.err(self.cancel(r1["id"]), 409, "conflict", "cancel CONFIRMED")
        self.err(self.confirm(r2["id"]), 409, "conflict", "confirm CANCELED")
        self.assert_res(self.get_res(r1["id"]), status="CONFIRMED", items=[("A", 1)], expires_at=T0 + 600,
                        order_id=oid, rid=r1["id"])
        self.assert_res(self.get_res(r2["id"]), status="CANCELED", items=[("A", 2)], expires_at=T0 + 600,
                        order_id=None, rid=r2["id"])
        self.assert_item("A", 9, 0, 1)
        self.assertEqual(self.proj(self.events()), self.proj(before), "409 transitions must not add events")


# =====================================================================================
class ExpirationTests(ServiceTestCase):
    group = "expiration"

    def test_expiry_boundary_for_confirm_and_cancel(self):
        self.put_item("A", 10)
        rids = [self.create([("A", q)], 10)["id"] for q in (1, 2, 3, 4)]
        self.clock(T0 + 9)
        self.ok(self.confirm(rids[0]), 200, "confirm one second before expiry")
        self.ok(self.cancel(rids[1]), 200, "cancel one second before expiry")
        self.clock(T0 + 10)
        self.err(self.confirm(rids[2]), 409, "conflict", "confirm at now == expires_at")
        self.err(self.cancel(rids[3]), 409, "conflict", "cancel at now == expires_at")
        for rid, q in ((rids[2], 3), (rids[3], 4)):
            self.assert_res(self.get_res(rid), status="EXPIRED", items=[("A", q)], expires_at=T0 + 10,
                            order_id=None, rid=rid)
        self.assertEqual(self.get_res(rids[0]).get("status"), "CONFIRMED")
        self.assertEqual(self.get_res(rids[1]).get("status"), "CANCELED")
        self.assert_item("A", 9, 0, 1)
        evs = self.assert_counts({"item_created": 1, "reservation_created": 4, "reservation_confirmed": 1,
                                  "reservation_canceled": 1, "reservation_expired": 2})
        self.assertEqual(sorted(t for t in self.tuples(evs) if t[0] == "reservation_expired"),
                         sorted([("reservation_expired", rids[2], T0 + 10),
                                 ("reservation_expired", rids[3], T0 + 10)]))

    def test_read_requests_expire_and_release_once(self):
        self.put_item("A", 10)
        r1 = self.create([("A", 3)], 10)
        r2 = self.create([("A", 2)], 20)
        self.clock(T0 + 10)
        self.assert_item("A", 8, 2, 0, "first GET at expiry of r1")
        self.assert_item("A", 8, 2, 0, "repeated GET must not release again")
        self.assertEqual(self.list_items(), [{"sku": "A", "available": 8, "reserved": 2, "sold": 0}])
        self.assertEqual(self.get_res(r1["id"]).get("status"), "EXPIRED")
        self.assertEqual(self.get_res(r2["id"]).get("status"), "ACTIVE")
        self.clock(T0 + 25)
        self.assert_res(self.get_res(r2["id"]), status="EXPIRED", items=[("A", 2)], expires_at=T0 + 20,
                        order_id=None, rid=r2["id"], ctx="GET reservation triggers its own expiry")
        self.assert_item("A", 10, 0, 0)
        self.assertEqual(self.tuples(self.events()),
                         [("item_created", "A", T0), ("reservation_created", r1["id"], T0),
                          ("reservation_created", r2["id"], T0), ("reservation_expired", r1["id"], T0 + 10),
                          ("reservation_expired", r2["id"], T0 + 25)])

    def test_audit_request_triggers_expiry(self):
        self.put_item("A", 10)
        j = self.create([("A", 6)], 5)
        self.clock(T0 + 5)
        evs = self.events()  # first request at the new time is GET /audit
        self.assertEqual(self.tuples(evs)[-1], ("reservation_expired", j["id"], T0 + 5),
                         "GET /audit must sweep due expirations before listing")
        self.assert_item("A", 10, 0, 0)
        self.assert_counts({"item_created": 1, "reservation_created": 1, "reservation_expired": 1})

    def test_rejected_recognized_requests_commit_sweep(self):
        self.put_item("A", 10)
        rids = [self.create([("A", 1)], ttl)["id"] for ttl in (10, 20, 30, 40)]
        self.clock(T0 + 10)
        self.err(self.req("GET", "/items/NOPE"), 404, "not_found")
        self.clock(T0 + 20)
        self.err(self.restock("A", 0), 400, "invalid_request")
        self.clock(T0 + 30)
        self.err(self.req("PUT", "/items/A", {"stock": 1}), 409, "conflict")
        self.clock(T0 + 40)
        self.err(self.confirm("no-such-reservation"), 404, "not_found")
        self.clock(T0 + 50)
        # 'at' of each expiry event proves which (rejected) request committed the sweep.
        self.assertEqual(self.tuples(self.events()),
                         [("item_created", "A", T0)] + [("reservation_created", r, T0) for r in rids]
                         + [("reservation_expired", rids[0], T0 + 10), ("reservation_expired", rids[1], T0 + 20),
                            ("reservation_expired", rids[2], T0 + 30), ("reservation_expired", rids[3], T0 + 40)])
        self.assert_item("A", 10, 0, 0)

    def test_due_expiry_releases_stock_for_new_reservation(self):
        self.put_item("A", 5)
        r1 = self.create([("A", 5)], 10)
        self.clock(T0 + 9)
        self.err(self.reserve([("A", 1)], 10, key="K2"), 409, "insufficient_stock", "one second before expiry")
        self.clock(T0 + 10)
        r2 = self.create([("A", 5)], 10, key="K2", ctx="due expiry must free stock before reserving")
        self.assertEqual(self.get_res(r1["id"]).get("status"), "EXPIRED")
        self.assert_item("A", 0, 5, 0)
        self.assertEqual(self.tuples(self.events()),
                         [("item_created", "A", T0), ("reservation_created", r1["id"], T0),
                          ("reservation_expired", r1["id"], T0 + 10), ("reservation_created", r2["id"], T0 + 10)])

    def test_terminal_reservations_do_not_expire(self):
        self.put_item("A", 20)
        r1 = self.create([("A", 1)], 10)
        r2 = self.create([("A", 2)], 10)
        r3 = self.create([("A", 3)], 10)
        r4 = self.create([("A", 4)], 100)
        self.clock(T0 + 1)
        oid = self.ok(self.confirm(r1["id"])).get("order_id")
        self.ok(self.cancel(r2["id"]))
        self.clock(T0 + 50)
        self.assert_item("A", 15, 4, 1)
        self.assert_res(self.get_res(r1["id"]), status="CONFIRMED", items=[("A", 1)], expires_at=T0 + 10,
                        order_id=oid, rid=r1["id"])
        self.assert_res(self.get_res(r2["id"]), status="CANCELED", items=[("A", 2)], expires_at=T0 + 10,
                        rid=r2["id"])
        self.assertEqual(self.get_res(r3["id"]).get("status"), "EXPIRED")
        self.assertEqual(self.get_res(r4["id"]).get("status"), "ACTIVE")
        self.clock(T0 + 100)
        self.assert_item("A", 19, 0, 1)
        evs = self.events()
        self.assertEqual([t for t in self.tuples(evs) if t[0] == "reservation_expired"],
                         [("reservation_expired", r3["id"], T0 + 50), ("reservation_expired", r4["id"], T0 + 100)])

    def test_expiry_after_restart_released_once(self):
        self.put_item("A", 10)
        j = self.create([("A", 4)], 10)
        self.srv.stop()
        self.clock(T0 + 10)
        self.srv.start()
        self.assert_res(self.get_res(j["id"]), status="EXPIRED", items=[("A", 4)], expires_at=T0 + 10,
                        rid=j["id"], ctx="after restart past expiry")
        self.assert_item("A", 10, 0, 0)
        self.srv.restart()
        self.assert_item("A", 10, 0, 0, "second restart must not release again")
        self.assertEqual(self.get_res(j["id"]).get("status"), "EXPIRED")
        evs = self.assert_counts({"item_created": 1, "reservation_created": 1, "reservation_expired": 1})
        self.assertEqual(self.tuples(evs)[-1], ("reservation_expired", j["id"], T0 + 10))


# =====================================================================================
class AuditTests(ServiceTestCase):
    group = "audit"

    def test_event_sequence_types_entities_and_times(self):
        self.put_item("A", 10)
        self.clock(T0 + 1)
        self.put_item("B", 5)
        self.clock(T0 + 2)
        self.ok(self.restock("A", 3))
        self.clock(T0 + 3)
        r1 = self.create([("A", 2), ("B", 1)], 100)
        self.clock(T0 + 4)
        self.ok(self.confirm(r1["id"]))
        self.clock(T0 + 5)
        r2 = self.create([("A", 1)], 100)
        self.clock(T0 + 6)
        self.ok(self.cancel(r2["id"]))
        self.clock(T0 + 7)
        r3 = self.create([("B", 2)], 3)
        self.clock(T0 + 10)
        self.assert_item("B", 4, 0, 1)
        self.assertEqual(self.tuples(self.events()),
                         [("item_created", "A", T0), ("item_created", "B", T0 + 1), ("item_restocked", "A", T0 + 2),
                          ("reservation_created", r1["id"], T0 + 3), ("reservation_confirmed", r1["id"], T0 + 4),
                          ("reservation_created", r2["id"], T0 + 5), ("reservation_canceled", r2["id"], T0 + 6),
                          ("reservation_created", r3["id"], T0 + 7), ("reservation_expired", r3["id"], T0 + 10)])

    def test_pagination_defaults_and_limits(self):
        skus = [f"P{i:03d}" for i in range(205)]
        for s in skus:
            self.put_item(s, 1)
        full = self.events()
        self.assertEqual([(e["type"], e["entity_id"]) for e in full], [("item_created", s) for s in skus])
        seqs = [e["seq"] for e in full]
        P = self.proj

        def page(query):
            j = self.ok(self.req("GET", "/audit" + query), 200, f"GET /audit{query}")
            evs = j.get("events")
            self.assertIsInstance(evs, list, query)
            for e in evs:
                self.check_event(e, 0)
            return P(evs), norm(j.get("next_after", MISSING))

        self.assertEqual(page(""), (P(full[:100]), seqs[99]), "defaults after=0 limit=100")
        self.assertEqual(page("?limit=200"), (P(full[:200]), seqs[199]), "limit=200")
        self.assertEqual(page(f"?after={seqs[199]}&limit=200"), (P(full[200:]), seqs[204]), "tail page")
        self.assertEqual(page(f"?after={seqs[2]}&limit=3"), (P(full[3:6]), seqs[5]), "after/limit window")
        self.assertEqual(page(f"?after={seqs[204]}"), ([], seqs[204]), "no events after last seq")
        self.assertEqual(page("?after=1000000000&limit=5"), ([], 1000000000), "next_after echoes after")
        walked, after = [], 0
        for _ in range(100):
            evs, nxt = page(f"?after={after}&limit=7")
            if not evs:
                self.assertEqual(nxt, after)
                break
            self.assertEqual(nxt, evs[-1][0])
            walked.extend(evs)
            after = nxt
        self.assertEqual(walked, P(full), "walking with limit=7 must reproduce the full ordered log")

    def test_failed_replayed_and_read_requests_add_no_events(self):
        self.put_item("A", 10)
        self.put_item("B", 5)
        r1 = self.create([("A", 2)], 100, key="K1")
        r2 = self.create([("A", 1)], 100, key="K2")
        oid = self.ok(self.confirm(r2["id"])).get("order_id")
        r3 = self.create([("B", 1)], 100, key="K3")
        self.ok(self.cancel(r3["id"]))
        before_events = self.proj(self.events())
        before_items = self.list_items()
        self.clock(T0 + 50)
        self.ok(self.reserve([("A", 2)], 100, key="K1"), 200, "replay K1")
        self.ok(self.reserve([("A", 1)], 100, key="K2"), 200, "replay K2")
        self.ok(self.reserve([("B", 1)], 100, key="K3"), 200, "replay K3")
        self.ok(self.confirm(r2["id"]), 200, "confirm replay")
        self.ok(self.cancel(r3["id"]), 200, "cancel replay")
        self.err(self.req("PUT", "/items/A", {"stock": 3}), 409, "conflict")
        self.err(self.req("PUT", "/items/bad.sku", {"stock": 3}), 400, "invalid_request")
        self.err(self.req("PUT", "/items/C", {"stock": -1}), 400, "invalid_request")
        self.err(self.restock("MISSING", 1), 404, "not_found")
        self.err(self.restock("A", 0), 400, "invalid_request")
        self.err(self.reserve([("A", 100)], 100), 409, "insufficient_stock")
        self.err(self.reserve([("A", 1), ("NOPE", 1)], 100), 404, "not_found")
        self.err(self.reserve([("A", 3)], 100, key="K1"), 409, "conflict")
        self.err(self.reserve([("A", 1)], 100, key=None), 400, "invalid_request")
        self.err(self.confirm(r3["id"]), 409, "conflict")
        self.err(self.cancel(r2["id"]), 409, "conflict")
        self.err(self.confirm("no-such-id"), 404, "not_found")
        self.err(self.confirm(r1["id"], raw=b'{"x":1}'), 400, "invalid_request")
        self.err(self.req("DELETE", "/items/A"), 405, "method_not_allowed")
        self.err(self.req("GET", "/nope"), 404, "not_found")
        for path in ("/items", "/items/A", f"/reservations/{rp(r1['id'])}", f"/orders/{rp(oid)}", "/audit?limit=5"):
            self.ok(self.req("GET", path), 200, f"read {path}")
        self.assertEqual(self.list_items(), before_items, "inventory must be unchanged")
        self.assertEqual(self.proj(self.events()), before_events,
                         "replays, reads and rejected requests must not add audit events")

    def test_audit_durable_across_restart(self):
        self.put_item("A", 10)
        self.clock(T0 + 1)
        self.put_item("B", 10)
        self.clock(T0 + 2)
        self.ok(self.restock("A", 1))
        self.clock(T0 + 3)
        r1 = self.create([("A", 1)], 100)
        self.clock(T0 + 4)
        self.ok(self.confirm(r1["id"]))
        self.clock(T0 + 5)
        r2 = self.create([("B", 2)], 5)
        e1 = self.proj(self.events())
        self.assertEqual(len(e1), 6)
        self.srv.restart()
        self.assertEqual(self.proj(self.events()), e1, "audit log must be identical after restart")
        self.srv.stop()
        self.clock(T0 + 10)
        self.srv.start()
        e2 = self.events()
        self.assertEqual(self.proj(e2)[:6], e1, "pre-restart events must be preserved")
        self.assertEqual(self.tuples(e2)[6:], [("reservation_expired", r2["id"], T0 + 10)])
        self.put_item("C", 1)
        e3 = self.events()
        self.assertEqual(self.proj(e3)[:7], self.proj(e2))
        self.assertEqual(self.tuples(e3)[7:], [("item_created", "C", T0 + 10)])
        self.assertGreater(e3[-1]["seq"], max(s for s, _, _, _ in e1))


# =====================================================================================
class ConcurrencyTests(ServiceTestCase):
    group = "concurrency"

    def test_30_distinct_reservations_stock_10(self):
        self.put_item("A", 10)
        keys = [f"c-{i}" for i in range(30)]
        res = run_concurrently([lambda k=k: self.reserve([("A", 1)], 600, key=k) for k in keys])
        self.assertEqual(tally(res), {"201": 10, "409 insufficient_stock": 20}, "status tally")
        ids = [self.ok(r, 201).get("id") for r in res if r.status == 201]
        self.assertEqual(len(set(ids)), 10, "10 distinct reservation ids")
        self.assert_item("A", 0, 10, 0)
        for rid in ids:
            self.assert_res(self.get_res(rid), status="ACTIVE", items=[("A", 1)], expires_at=T0 + 600, rid=rid)
        self.assert_counts({"item_created": 1, "reservation_created": 10})

    def test_30_identical_key_identical_payload(self):
        self.put_item("A", 100)
        self.put_item("B", 100)
        forms = ([("A", 3), ("B", 1)], [("B", 1), ("A", 3)])
        res = run_concurrently([lambda i=i: self.reserve(forms[i % 2], 600, key="same-key") for i in range(30)])
        self.assertEqual(tally(res), {"201": 1, "200": 29}, "exactly one creation, 29 replays")
        rid = next(self.ok(r, 201).get("id") for r in res if r.status == 201)
        for r in res:
            self.assert_res(r.json, status="ACTIVE", items=[("A", 3), ("B", 1)], expires_at=T0 + 600, rid=rid,
                            ctx="every response must describe the single reservation")
        self.assert_item("A", 97, 3, 0)
        self.assert_item("B", 99, 1, 0)
        self.assert_counts({"item_created": 2, "reservation_created": 1})

    def test_30_same_key_different_payloads(self):
        self.put_item("A", 1000)
        res = run_concurrently([lambda q=q: self.reserve([("A", q)], 600, key="race-key") for q in range(1, 31)])
        self.assertEqual(tally(res), {"201": 1, "409 conflict": 29}, "one winner, others idempotency conflict")
        win = next(self.ok(r, 201) for r in res if r.status == 201)
        items = res_view(win)["items"]
        if not (isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict)
                and type(items[0].get("quantity")) is int and 1 <= items[0]["quantity"] <= 30):
            self.fail(f"winning reservation must contain exactly one A item with an integer quantity; got {items!r}")
        q = items[0]["quantity"]
        self.assert_item("A", 1000 - q, q, 0)
        self.assert_res(self.ok(self.reserve([("A", q)], 600, key="race-key"), 200), status="ACTIVE",
                        items=[("A", q)], expires_at=T0 + 600, rid=win["id"], ctx="replay winner payload")
        self.assert_counts({"item_created": 1, "reservation_created": 1})

    def test_concurrent_multi_sku_all_or_nothing(self):
        self.put_item("A", 10)
        self.put_item("B", 5)
        forms = ([("A", 1), ("B", 1)], [("B", 1), ("A", 1)])
        keys = [f"m-{i}" for i in range(30)]
        res = run_concurrently([lambda i=i: self.reserve(forms[i % 2], 600, key=keys[i]) for i in range(30)])
        self.assertEqual(tally(res), {"201": 5, "409 insufficient_stock": 25}, "status tally")
        self.assert_item("A", 5, 5, 0, "no partial reservation of A")
        self.assert_item("B", 0, 5, 0)
        for r in res:
            if r.status == 201:
                self.assert_res(self.get_res(r.json["id"]), status="ACTIVE", items=[("A", 1), ("B", 1)],
                                expires_at=T0 + 600, rid=r.json["id"])
        self.assert_counts({"item_created": 2, "reservation_created": 5})

    def test_concurrent_confirm_cancel_race(self):
        self.put_item("A", 100)
        rids = [self.create([("A", 2)], 600)["id"] for _ in range(10)]
        meta = [(rid, action) for rid in rids for action in ("confirm", "cancel", "confirm")]
        res = run_concurrently([lambda rid=rid, a=a: self.req("POST", f"/reservations/{rp(rid)}/{a}")
                                for rid, a in meta])
        confirmed = 0
        for rid in rids:
            final = self.get_res(rid)
            pairs = [(a, r) for (x, a), r in zip(meta, res) if x == rid]
            st = final.get("status")
            if st == "CONFIRMED":
                confirmed += 1
                self.assert_res(final, status="CONFIRMED", items=[("A", 2)], expires_at=T0 + 600, order_id=ANY,
                                rid=rid)
                for a, r in pairs:
                    if a == "confirm":
                        self.assertEqual(norm(res_view(self.ok(r, 200, "confirm winner/replay"))),
                                         norm(res_view(final)), "confirm responses must share one order_id")
                    else:
                        self.err(r, 409, "conflict", "cancel losing to confirm")
                order = self.ok(self.req("GET", f"/orders/{rp(final['order_id'])}"))
                self.assertEqual(norm(order_view(order)),
                                 {"id": final["order_id"], "reservation_id": rid, "items": item_list([("A", 2)]),
                                  "confirmed_at": T0})
            elif st == "CANCELED":
                self.assert_res(final, status="CANCELED", items=[("A", 2)], expires_at=T0 + 600, rid=rid)
                for a, r in pairs:
                    if a == "cancel":
                        self.ok(r, 200, "cancel winner")
                    else:
                        self.err(r, 409, "conflict", "confirm losing to cancel")
            else:
                self.fail(f"reservation must end CONFIRMED or CANCELED after race; got {st!r}")
        self.assert_item("A", 100 - 2 * confirmed, 0, 2 * confirmed)
        evs = self.assert_counts({"item_created": 1, "reservation_created": 10, "reservation_confirmed": confirmed,
                                  "reservation_canceled": 10 - confirmed})
        terminal = Counter(e["entity_id"] for e in evs
                           if e["type"] in ("reservation_confirmed", "reservation_canceled"))
        self.assertEqual(dict(terminal), {rid: 1 for rid in rids}, "exactly one terminal event per reservation")

    def test_concurrent_actions_at_exact_expiry(self):
        self.put_item("A", 20)
        rids = [self.create([("A", 2)], 10)["id"] for _ in range(10)]
        self.clock(T0 + 10)
        calls = []
        for rid in rids:
            calls.append(lambda rid=rid: self.confirm(rid))
            calls.append(lambda rid=rid: self.cancel(rid))
            calls.append(lambda: self.req("GET", "/items/A"))
        res = run_concurrently(calls)
        for i, r in enumerate(res):
            if i % 3 == 2:
                self.assert_item("A", 20, 0, 0, "concurrent GET at expiry", obj=self.ok(r))
            else:
                self.err(r, 409, "conflict", "confirm/cancel at now == expires_at")
        for rid in rids:
            self.assert_res(self.get_res(rid), status="EXPIRED", items=[("A", 2)], expires_at=T0 + 10,
                            order_id=None, rid=rid)
        self.assert_item("A", 20, 0, 0)
        evs = self.assert_counts({"item_created": 1, "reservation_created": 10, "reservation_expired": 10})
        self.assertEqual(sorted(e["entity_id"] for e in evs if e["type"] == "reservation_expired"), sorted(rids))

    def test_concurrent_restock_and_reserve_conservation(self):
        self.put_item("A", 0)
        keys = [f"r-{i}" for i in range(15)]
        calls = []
        for i in range(15):
            calls.append(lambda: self.restock("A", 1))
            calls.append(lambda k=keys[i]: self.reserve([("A", 1)], 600, key=k))
        res = run_concurrently(calls)
        restocks, reserves = res[0::2], res[1::2]
        self.assertEqual(tally(restocks), {"200": 15}, "all restocks succeed")
        t = tally(reserves)
        self.assertEqual(set(t) - {"201", "409 insufficient_stock"}, set(), f"reservation statuses {t}")
        n = t.get("201", 0)
        self.assert_item("A", 15 - n, n, 0, "conservation after restock/reserve race")
        self.assert_counts({"item_created": 1, "item_restocked": 15, "reservation_created": n})

    def test_concurrent_duplicate_item_creation(self):
        res = run_concurrently([lambda s=s: self.req("PUT", "/items/SAME", {"stock": s}) for s in range(1, 31)])
        self.assertEqual(tally(res), {"201": 1, "409 conflict": 29}, "exactly one creation")
        stock = next(self.ok(r, 201).get("available") for r in res if r.status == 201)
        self.assert_item("SAME", stock, 0, 0)
        self.assertEqual(self.tuples(self.events()), [("item_created", "SAME", T0)])


TEST_CLASSES = [StartupTests, DefaultClockTests, ValidationTests, InventoryTests, ReservationTests,
                IdempotencyTests, LifecycleTests, ExpirationTests, AuditTests, ConcurrencyTests]
