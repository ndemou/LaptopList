"""Field-level findings for existing records, edits and imports."""
import json
import re
from collections import defaultdict
from statistics import median
from settings import EXTRA_EMAIL_DOMAIN, address_domain, country_for_upn

CITIES = {"GR": ("Athens", "Thessaloniki"), "BG": ("Sofia",)}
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
        add("empty_hostname","error","hostname","A laptop needs a hostname / asset tag.")
    if state not in STATES:
        add("invalid_status","error","status","Choose a supported lifecycle status.")
    if a["country"] not in CITIES:
        add("invalid_country","error","country","The country of this laptop has not been established.")
    serial = serial_key(a["serial"])
    duplicates = [r["hostname"] for r in fleet.serials.get(serial, ()) if r["id"] != a.get("id")]
    if duplicates:
        add("serial_duplicate","error","serial hostname",f"Serial {serial} also belongs to {', '.join(duplicates)}. Check the physical labels.")
    if not serial and a["serial"]:
        add("serial_placeholder","error","serial","This is a placeholder. Clear the field or enter the manufacturer's serial.")
    elif not serial and state != "RETIRED":
        add("serial_missing","warning","serial","Manufacturer serial has not been recorded.")
    if state == "AT_USER" and not holder:
        add("no_holder","error","status assignee","AT_USER requires a named recipient. Record the holder or correct the status.")
    if holder and state in ("FREE", "RECEIVED", "RETIRED"):
        add("unexpected_holder","error","status assignee",f"{state} cannot have a personal assignee.")
    if holder:
        if holder["state"] == "Left":
            add("return_due","warning","status assignee","The holder has left. Record the physical return when it happens.")
        if len(fleet.holdings[holder["id"]]) > 1:
            add("multiple","warning","assignee","This person holds multiple laptops: "+", ".join(fleet.holdings[holder["id"]])+".")
        holder_country=country_for_upn(holder["upn"])
        if holder_country != a["country"]:
            holder_scope=holder_country or "an unconfigured country"
            add("cross_country","warning","assignee country",f"The holder's UPN belongs to {holder_scope}; the laptop belongs to {a['country']}.")
    if state in ("AT_USER","FREE") and a["issues"].strip().upper()=="MAJOR":
        add("major_issue","warning","status issues","A major hardware issue is recorded. Verify suitability for use.")
    if state == "IN_SERVICE" and not a["location"].strip() and not has_note:
        add("repair_location","warning","status location","Record the repair location or a repair reference.")
    if state in ("SPECIAL_USE","NOT4USER") and not has_note:
        add("purpose","warning","status",f"Add a short comment explaining the {state} use.")
    if state != "RETIRED":
        for key in ("cpu","disk","model"):
            if not a[key]:
                add("missing_"+key,"warning",key,f"{key.upper() if key in ('cpu','ram') else key.title()} has not been recorded.")
    ram = capacity(a["ram"])
    if ram is not None and ram < 0:
        add("negative_ram","error","ram","RAM capacity cannot be negative. Enter a capacity in GB or TB.")
    if a["disk"]:
        disk = capacity(a["disk"])
        if disk is not None and disk < 0:
            add("negative_disk","error","disk","Disk capacity cannot be negative. Enter a capacity in GB or TB.")
        elif disk is None or not 1 <= disk <= 65536:
            add("unusual_disk","warning","disk",f"Check the disk capacity and units ({a['disk']}).")
        else:
            peers = fleet.model_disks.get(a["model"].casefold(), ())
            if len(peers) >= 4:
                typical = median(peers)
                if disk >= 4 * typical or disk <= typical / 4:
                    add("model_disk","warning","disk model",f"Check disk: {a['disk']}. The median for this model is {typical:,.0f} GB.")
    similar = [r["hostname"] for r in fleet.numbers.get(asset_number(host), ()) if r["id"] != a.get("id")]
    if similar or host.upper().startswith("RSP"):
        add("similar_host","warning","hostname","Check the asset tag. "+("Similar hostname: "+", ".join(similar) if similar else "RSP resembles the RPS prefix."))
    return found


def person_findings(p, fleet):
    out = []
    def add(code, fields, msg):
        out.append(finding(code,"warning",fields,msg))
    country=country_for_upn(p["upn"])
    if not country:
        out.append(finding("invalid_upn","error","upn","Use a configured country UPN domain."))
    if p["city"] and p["city"] not in CITIES.get(country,()):
        out.append(finding("invalid_city","error","city upn","The city does not belong to the UPN country."))
    if any(address_domain(v)!=EXTRA_EMAIL_DOMAIN for v in p["emails"]):
        out.append(finding("invalid_email","error","emails",f"Additional addresses must end in @{EXTRA_EMAIL_DOMAIN}."))
    held = fleet.holdings.get(p.get("id"), ())
    if held and p["state"] == "Left":
        add("return_due","state laptops","Return outstanding: "+", ".join(held)+".")
    if not held and p["state"]=="Active" and p["employment"]=="Employee":
        add("needs_laptop","employment laptops","This active employee has no assigned laptop.")
    if len(held)>1:
        add("multiple","laptops","Multiple laptops: "+", ".join(held)+".")
    missing = [k for k in ("first","last","city","emails") if not p[k]]
    if missing:
        add("profile"," ".join(missing),"Profile missing: "+", ".join(missing)+".")
    if p["employment"]=="Unverified":
        add("unverified","employment","Match this workbook identity to AD or verify a manual non-employee profile.")
    same = fleet.names.get((p["first"][:4].casefold(),p["last"].casefold()), ())
    if any(v["id"]!=p.get("id") for v in same):
        add("similar_name","first last upn","Another person has the same shortened display name. Verify the UPN and city.")
    for email in p["emails"]:
        others = [v["upn"] for v in fleet.emails.get(email.casefold(), ()) if v["id"]!=p.get("id")]
        if others:
            add("shared_email","emails upn",f"{email} is also linked to {', '.join(others)}. Check for a renamed account.")
    return out
