"""Rules for laptop sort order, the UPN name check, extra-domain UPNs and rejection wording."""
import json
import sqlite3
import unittest
from unittest import mock

from commands import address
from settings import EXTRA_EMAIL_DOMAIN, UPN_DOMAINS
from validation import Fleet, asset_sort_key, laptop_findings, name_rule_message, person_findings

GR = UPN_DOMAINS["GR"]
BG = UPN_DOMAINS["BG"]


def make_fleet(people=(), laptops=()):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE person(id INTEGER PRIMARY KEY, upn TEXT, first TEXT, last TEXT, state TEXT, emails TEXT)")
    db.execute("CREATE TABLE laptop(id INTEGER PRIMARY KEY, hostname TEXT, serial TEXT, assignee INTEGER, model TEXT, disk TEXT)")
    for p in people:
        db.execute("INSERT INTO person VALUES(?,?,?,?,?,?)",
                   (p["id"], p["upn"], p["first"], p["last"], p["state"], json.dumps(p["emails"])))
    for a in laptops:
        db.execute("INSERT INTO laptop VALUES(?,?,?,?,?,?)",
                   (a["id"], a["hostname"], a["serial"], a.get("assignee"), a.get("model", ""), a.get("disk", "")))
    return Fleet(db)


def person(**changes):
    record = {"id": 2, "upn": f"alex.example@{GR}", "first": "Alex", "last": "Example", "city": "Athens",
              "emails": [f"alex.example@{EXTRA_EMAIL_DOMAIN}"], "employment": "Employee", "state": "Active"}
    record.update(changes)
    return record


class RuleTests(unittest.TestCase):
    def test_laptops_sort_by_number_and_ignore_the_prefix(self):
        hosts = ["ALPHA0456-PC", "BETA0010-PC", "GAMMA0100", "ALPHA0009", "TEST-PC"]
        self.assertEqual(
            sorted(hosts, key=asset_sort_key),
            ["ALPHA0009", "BETA0010-PC", "GAMMA0100", "ALPHA0456-PC", "TEST-PC"])

    def test_same_number_with_different_prefixes_stays_together(self):
        hosts = ["GAMMA1234", "ALPHA1234", "BETA1234"]
        self.assertEqual(sorted(hosts, key=asset_sort_key), ["ALPHA1234", "BETA1234", "GAMMA1234"])

    def test_name_rule_accepts_matching_names(self):
        self.assertIsNone(name_rule_message(f"jose.muller@{BG}", "José", "Müller"))
        self.assertIsNone(name_rule_message(f"anna.maria.lee@{GR}", "Anna Maria", "Lee"))

    def test_name_rule_skips_records_without_both_names(self):
        self.assertIsNone(name_rule_message(f"alex.example@{GR}", "", ""))

    def test_name_rule_flags_a_mismatch(self):
        message = name_rule_message(f"lee.kim@{GR}", "Sam", "Rivera")
        self.assertIn(f"sam.rivera@{GR}", message)

    def test_configured_exceptions_are_not_flagged(self):
        upn = f"front.desk@{GR}"
        with mock.patch("validation.NAME_RULE_EXCEPTIONS", frozenset({upn})):
            self.assertIsNone(name_rule_message(upn, "Front", "Office"))
            self.assertIsNotNone(name_rule_message(f"other.person@{GR}", "Front", "Office"))

    def test_extra_domain_upn_is_ambiguous_not_invalid(self):
        record = person(upn=f"x.y@{EXTRA_EMAIL_DOMAIN}", first="X", last="Y", city="", emails=[],
                        employment="Non-employee")
        levels = {f["code"]: f["level"] for f in person_findings(record, make_fleet([record]))}
        self.assertEqual(levels.get("ambiguous_upn"), "warning")
        self.assertNotIn("invalid_upn", levels)

    def test_unverified_reminder_names_the_upn_domains_without_an_error(self):
        record = person(upn=f"pat.example@{GR}", first="Pat", last="Example", employment="Unverified",
                        emails=[f"pat.example@{EXTRA_EMAIL_DOMAIN}"])
        laptop = {"id": 116, "hostname": "ALPHA0476-PC", "serial": "SN476", "assignee": 2}
        findings = person_findings(record, make_fleet([record], [laptop]))
        self.assertEqual([f["code"] for f in findings if f["level"] == "error"], [])
        unverified = [f for f in findings if f["code"] == "unverified"]
        self.assertEqual(len(unverified), 1)
        self.assertIn(f"{GR} or {BG}", unverified[0]["message"])

    def test_unverified_reminder_depends_only_on_the_upn(self):
        laptop = {"id": 116, "hostname": "ALPHA0476-PC", "serial": "SN476", "assignee": 2}

        def unverified(emails):
            record = person(upn=f"pat.example@{GR}", first="Pat", last="Example",
                            employment="Unverified", emails=emails)
            return [f["message"] for f in person_findings(record, make_fleet([record], [laptop]))
                    if f["code"] == "unverified"]

        with_extra = unverified([f"pat.example@{EXTRA_EMAIL_DOMAIN}"])
        self.assertEqual(with_extra, unverified([]))
        self.assertNotIn(EXTRA_EMAIL_DOMAIN, with_extra[0])

    def test_holder_with_an_extra_domain_upn_gives_no_cross_country_warning(self):
        holder = person(id=3, upn=f"z.w@{EXTRA_EMAIL_DOMAIN}", first="Z", last="W", city="", emails=[],
                        employment="Non-employee")
        laptop = {"id": 5, "hostname": "ALPHA0500-PC", "serial": "SN500", "country": "GR", "status": "AT_USER",
                  "assignee": 3, "issues": "", "location": "", "cpu": "i7", "disk": "512 GB",
                  "model": "Model X", "ram": "16 GB"}
        fleet = make_fleet([holder], [{"id": 5, "hostname": "ALPHA0500-PC", "serial": "SN500", "assignee": 3}])
        codes = {f["code"] for f in laptop_findings(laptop, fleet)}
        self.assertNotIn("cross_country", codes)

    def test_address_error_names_the_value_and_the_domains(self):
        with self.assertRaises(ValueError) as caught:
            address("someone@other.example", (GR, BG))
        self.assertIn("'someone@other.example'", str(caught.exception))
        self.assertIn(f"@{GR} or @{BG}", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
