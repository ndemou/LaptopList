"""Field-level findings for existing records, edits and imports."""
import json
import re
import unicodedata
from collections import defaultdict
from statistics import median
from settings import EXTRA_EMAIL_DOMAIN, NAME_RULE_EXCEPTIONS, UPN_DOMAINS, address_domain, country_for_upn

CITIES = {"GR": ("Athens", "Thessaloniki"), "BG": ("Sofia",)}
COUNTRY_NAMES = {"GR": "Greece", "BG": "Bulgaria"}
COUNTRY_ADJECTIVES = {"GR": "Greek", "BG": "Bulgarian"}
STATES = ("RECEIVED", "FREE", "AT_USER", "IN_SERVICE", "SPECIAL_USE", "NOT4USER", "RETIRED")
PLACEHOLDERS = {"", "0", "1", "-", "N/A", "NA", "NONE", "UNKNOWN", "DONTCARE", "LENOVO",
                "OEM1", "DEFAULT STRING", "TO BE FILLED BY O.E.M.", "SYSTEM SERIAL NUMBER"}
CAPACITY = re.compile(r"([+-]?\d+(?:[.,]\d+)?)\s*(GB|TB|MB|GIB|TIB|MIB)?", re.I)


def serial_key(value):
    value = (value or "").strip().upper()
    return "" if value in PLACEHOLDERS else value


def cpu_class(raw):
    rules = (
        (r"\bRyzen\s*AI\s*([3579])\b", "R{} AI"),
        (r"\b(?:Ryzen\s*|R)([3579])\b", "R{}"),
        (r"\bi([3579])\b", "i{}"),
        (r"\bUltra\s+([3579])\b", "Ultra {}"),
        (r"\bCore\s+([3579])\b", "Core {}"),
        (r"\bM([1-9]\d*)\b", "M{}"),
    )
    cleaned = raw.translate({ord("™"): None, ord("®"): None})
    for pattern, label in rules:
        if match := re.search(pattern, cleaned, re.I):
            return label.format(match[1])
    return raw


def capacity(raw):
    match = CAPACITY.fullmatch(raw.strip())
    if not match:
        return None
    scale = {"TB":1024, "TIB":1024, "MB":1/1024, "MIB":1/1024}.get((match[2] or "").upper(), 1)
    return float(match[1].replace(",", ".")) * scale


def capacity_label(raw, *, keep_precision=False):
    amount = capacity(raw)
    if amount is None or re.search("[a-z]", raw, re.I):
        return raw
    if keep_precision:
        return f"{raw.strip()} GB"
    return f"{amount:,.0f} GB" if amount >= 1 else f"{amount:g} GB"


def hardware_highlights(year, ram, current_year):
    highlights = {}
    if re.fullmatch(r"[1-9][0-9]{3}", year) and int(year) >= 1980:
        age = current_year - int(year)
        if age >= 4:
            highlights["year"] = {"band": f"age-{min(age, 6)}", "label": f"Model age: {age} years"}

    gb = capacity(ram)
    if gb is not None and gb >= 0:
        if gb < 12:
            highlights["ram"] = {"band": "ram-low", "label": "Low RAM: below 12 GB"}
        elif gb < 16:
            highlights["ram"] = {"band": "ram-moderate", "label": "Moderate RAM: 12 to under 16 GB"}
        elif gb >= 32:
            highlights["ram"] = {"band": "ram-high", "label": "High RAM: 32 GB or more"}
    return highlights


def asset_number(hostname):
    m = re.fullmatch(r"(?:RPS|RSP|GRWS|BGWS)[- ]?(\d{4,})(?:-PC)?", hostname, re.I)
    return m[1] if m else None


def asset_sort_key(hostname):
    """Order laptops by their asset number; any letters before the number are ignored."""
    text = hostname or ""
    match = re.fullmatch(r"[A-Za-z]+[- ]?(\d+)(?:-PC)?", text)
    if match:
        return (0, int(match[1]), text.casefold())
    return (1, 0, text.casefold())


def name_key(value):
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", value.lower())


def name_rule_message(upn, first, last):
    """Warn when the firstname.lastname part of a UPN does not spell out the names on the record."""
    if not first or not last or upn.casefold() in NAME_RULE_EXCEPTIONS:
        return None
    local, _, domain = upn.partition("@")
    if name_key(local) == name_key(first) + name_key(last):
        return None
    expected = ".".join(re.sub(r"\s+", ".", part.strip().casefold()) for part in (first, last))
    return (f"The UPN {upn} does not match the name on this record ({first} {last}). "
            f"The UPN should read {expected}@{domain}. (Hint: correct whichever is wrong, the name or the UPN.)")


def finding(code, level, fields, message):
    return {"code":code, "level":level, "fields":fields.split(), "message":message}


class Fleet:
    """One indexed snapshot per review. Queries used for writes run within the write transaction."""
    def __init__(self, db):
        self.serials = defaultdict(list)
        self.numbers = defaultdict(list)
        self.holdings = defaultdict(list)
        self.model_disks = defaultdict(list)
        self.emails = defaultdict(list)
        self.names = defaultdict(list)
        self.people = {}
        for p in db.execute("SELECT id,upn,first,last,state,emails FROM person"):
            self.people[p["id"]] = p
            for email in json.loads(p["emails"]):
                self.emails[email.casefold()].append(p)
            if p["first"] and p["last"]:
                self.names[(p["first"][:4].casefold(),p["last"].casefold())].append(p)
        for a in db.execute("SELECT id,hostname,serial,assignee,model,disk FROM laptop ORDER BY hostname"):
            if key := serial_key(a["serial"]):
                self.serials[key].append(a)
            if number := asset_number(a["hostname"]):
                self.numbers[number].append(a)
            if a["assignee"]:
                self.holdings[a["assignee"]].append(a["hostname"])
            if a["model"]:
                disk = capacity(a["disk"])
                if disk and disk > 0:
                    self.model_disks[a["model"].casefold()].append(disk)



def laptop_findings(a, fleet, has_note=False):
    found = []
    def add(code, level, fields, message):
        found.append(finding(code,level,fields,message))
    host, state = a["hostname"], a["status"]
    holder = fleet.people.get(a["assignee"])
    if not host.strip():
        add("empty_hostname","error","hostname","The hostname is empty. Every laptop needs one because it is the asset tag. (Hint: enter the asset tag, for example RPS0456-PC.)")
    if state not in STATES:
        add("invalid_status","error","status",f"'{state}' is not a supported lifecycle status. (Hint: choose one of the listed statuses.)")
    if a["country"] not in CITIES:
        add("invalid_country","error","country","This laptop has no valid country, so it is not counted in either workspace. (Hint: set the country to GR or BG.)")
    serial = serial_key(a["serial"])
    duplicates = [r["hostname"] for r in fleet.serials.get(serial, ()) if r["id"] != a.get("id")]
    if duplicates:
        add("serial_duplicate","error","serial hostname",f"Serial {serial} is also recorded on {', '.join(duplicates)}. One serial number cannot belong to two laptops. (Hint: check the physical labels; one entry may be mistyped.)")
    if not serial and a["serial"]:
        add("serial_placeholder","error","serial",f"'{a['serial']}' is a placeholder, not a manufacturer serial number. (Hint: clear the field or enter the serial from the label.)")
    elif not serial and state != "RETIRED":
        add("serial_missing","warning","serial","No manufacturer serial is recorded, so this laptop cannot be matched by serial number in device exports. (Hint: enter it from the label.)")
    if state == "AT_USER" and not holder:
        add("no_holder","error","status assignee","The status is AT_USER, but no person is assigned, so nobody holds the laptop. (Hint: assign the person, or change the status.)")
    if holder and state in ("FREE", "RECEIVED", "RETIRED"):
        add("unexpected_holder","error","status assignee",f"The status is {state}, which cannot have a personal assignee. (Hint: clear the assignee, or change the status.)")
    if holder:
        names = fleet.holdings[holder["id"]]
        if holder["state"] == "Left":
            add("return_due","warning","status assignee",f"The holder ({holder['upn']}) has left the company but still has this laptop. (Hint: record the physical return when it happens.)")
        if len(names) > 1:
            add("multiple","warning","assignee",f"The holder ({holder['upn']}) has {len(names)} laptops at once: "+", ".join(names)+". (Hint: confirm the extra laptop is approved.)")
        holder_country = country_for_upn(holder["upn"])
        if holder_country in CITIES and holder_country != a["country"]:
            add("cross_country","warning","assignee country",f"{host} is a {COUNTRY_ADJECTIVES.get(a['country'], a['country'])} laptop, but its holder {holder['upn']} is a {COUNTRY_ADJECTIVES.get(holder_country, holder_country)} account. (Hint: the holder needs an account in the laptop's country.)")
    if state in ("AT_USER","FREE") and a["issues"].strip().upper()=="MAJOR":
        add("major_issue","warning","status issues",f"Hardware issues is recorded as MAJOR while the laptop is {state}. (Hint: confirm it is still fit for use.)")
    if state == "IN_SERVICE" and not a["location"].strip() and not has_note:
        add("repair_location","warning","status location","The laptop is IN_SERVICE with no location or repair note, so its whereabouts are unknown. (Hint: record the repair location or a repair reference.)")
    if state in ("SPECIAL_USE","NOT4USER") and not has_note:
        add("purpose","warning","status",f"The laptop is {state} but has no comment explaining why. (Hint: add a short comment on its purpose.)")
    if state != "RETIRED":
        labels = {"cpu":"CPU","disk":"Disk","model":"Model"}
        for key in ("cpu","disk","model"):
            if not a[key]:
                add("missing_"+key,"warning",key,f"{labels[key]} is blank, so the hardware details of this laptop are incomplete. (Hint: enter it from the device specification.)")
    ram = capacity(a["ram"])
    if ram is not None and ram < 0:
        add("negative_ram","error","ram",f"RAM is negative ({a['ram']}), which is not a valid capacity. (Hint: enter the capacity in GB, for example 16 GB.)")
    if a["disk"]:
        disk = capacity(a["disk"])
        if disk is not None and disk < 0:
            add("negative_disk","error","disk",f"Disk is negative ({a['disk']}), which is not a valid capacity. (Hint: enter the capacity in GB or TB.)")
        elif disk is None:
            add("unusual_disk","warning","disk",f"Disk value '{a['disk']}' has no readable capacity or unit, so it cannot be compared with other laptops. (Hint: write it as a number with GB or TB, for example 512 GB.)")
        elif not 1 <= disk <= 65536:
            add("unusual_disk","warning","disk",f"Disk value '{a['disk']}' is outside the expected range of 1 GB to 64 TB. (Hint: check the number and its unit.)")
        else:
            peers = fleet.model_disks.get(a["model"].casefold(), ())
            if len(peers) >= 4:
                typical = median(peers)
                if disk >= 4 * typical or disk <= typical / 4:
                    add("model_disk","warning","disk model",f"Disk {a['disk']} is at least four times, or at most a quarter of, the {typical:,.0f} GB median for model {a['model']}. (Hint: check the disk size and its unit.)")
    similar = [r["hostname"] for r in fleet.numbers.get(asset_number(host), ()) if r["id"] != a.get("id")]
    if similar:
        add("similar_host","warning","hostname",f"Asset number {asset_number(host)} is also used by {', '.join(similar)}, so two laptops carry the same number. (Hint: check the labels; one prefix may be wrong.)")
    elif host.upper().startswith("RSP"):
        add("similar_host","warning","hostname",f"The prefix RSP in {host} is probably a typo for RPS. (Hint: rename it if RPS is correct.)")
    return found


def person_findings(p, fleet):
    out = []
    def add(code, fields, msg):
        out.append(finding(code,"warning",fields,msg))
    country=country_for_upn(p["upn"])
    upn_domains=" or ".join(UPN_DOMAINS.values())
    if address_domain(p["upn"])==EXTRA_EMAIL_DOMAIN:
        out.append(finding("ambiguous_upn","warning","upn",f"{p['upn']} is on the domain {EXTRA_EMAIL_DOMAIN}, which does not show the country, so the city cannot be checked. (Reminder: add the account on {upn_domains}.)"))
    elif not country:
        out.append(finding("invalid_upn","error","upn",f"'{p['upn']}' does not end in a configured UPN domain ({upn_domains}), so the country of this person cannot be determined. (Hint: use the account address.)"))
    if p["city"] and country in CITIES and p["city"] not in CITIES[country]:
        out.append(finding("invalid_city","error","city upn",f"The city '{p['city']}' is not valid for {COUNTRY_NAMES[country]}, the country of this UPN. (Hint: use {' or '.join(CITIES[country])}.)"))
    bad = [v for v in p["emails"] if address_domain(v)!=EXTRA_EMAIL_DOMAIN]
    if bad:
        out.append(finding("invalid_email","error","emails",f"'{bad[0]}' is not a @{EXTRA_EMAIL_DOMAIN} address, so it cannot be used as an additional address. (Hint: use an address that ends in @{EXTRA_EMAIL_DOMAIN}.)"))
    held = fleet.holdings.get(p.get("id"), ())
    if held and p["state"] == "Left":
        add("return_due","state laptops",f"{p['upn']} has left the company but still holds: "+", ".join(held)+". (Hint: record the physical return of each laptop.)")
    if not held and p["state"]=="Active" and p["employment"]=="Employee":
        add("needs_laptop","employment laptops",f"{p['upn']} is an active employee with no laptop assigned. (Hint: assign one when it is handed over.)")
    if len(held)>1:
        add("multiple","laptops",f"{p['upn']} holds {len(held)} laptops at once: "+", ".join(held)+". (Hint: confirm the extra laptop is approved.)")
    missing = [k for k in ("first","last","city","emails") if not p[k]]
    if missing:
        labels = {"first":"first name","last":"last name","city":"city","emails":"additional company address"}
        add("profile"," ".join(missing),"Missing: "+", ".join(labels[k] for k in missing)+". These fields identify the person in lists and exports. (Hint: complete them from the employee record.)")
    if p["employment"]=="Unverified":
        add("unverified","employment",f"{p['upn']} is recorded from the inventory workbook and is not yet matched to an AD account. (Reminder: confirm the account on {upn_domains} in AD, or complete a non-employee profile.)")
    if message := name_rule_message(p["upn"], p["first"], p["last"]):
        add("name_mismatch","upn first last",message)
    same = fleet.names.get((p["first"][:4].casefold(),p["last"].casefold()), ())
    if any(v["id"]!=p.get("id") for v in same):
        add("similar_name","first last upn",f"Another person also displays as '{p['first'][:4]}. {p['last']}', so names in lists cannot tell them apart. (Hint: compare the UPN and city.)")
    for email in p["emails"]:
        others = [v["upn"] for v in fleet.emails.get(email.casefold(), ()) if v["id"]!=p.get("id")]
        if others:
            add("shared_email","emails upn",f"The additional address {email} is also stored on {', '.join(others)}, so one address points to two records. (Hint: if an account was renamed, remove the old address from one record.)")
    return out
