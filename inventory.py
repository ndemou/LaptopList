"""SQLite schema and read models for the laptop and people registers."""
import json
import sqlite3
from settings import UPN_DOMAINS
from validation import CITIES, STATES, Fleet, asset_sort_key, laptop_findings, person_findings, cpu_class, capacity_label, hardware_highlights
from datetime import datetime, timedelta, timezone

LEGACY_RETIREMENT = ("DISPOSAL", "DISPOSED")
PAGE_SIZE = 400


def canonical_status(value):
    value=value.strip().upper()
    return "RETIRED" if value in LEGACY_RETIREMENT else value


HARDWARE = ("vendor", "model", "cpu", "ram", "disk", "year")
LAPTOP = ("hostname", "serial", "country", "status", "assignee", "location", *HARDWARE, "wifi", "issues")
PERSON = ("first", "last", "upn", "emails", "phone", "city", "employment", "state")
LABEL = {"first":"First name","last":"Last name","upn":"UPN","emails":"Additional emails","phone":"Contact phone","city":"City",
         "employment":"Employment","state":"Company status","hostname":"Hostname","serial":"Serial number",
         "country":"Country","status":"Status","assignee":"Assignee","location":"Location","vendor":"Manufacturer",
         "model":"Model","cpu":"CPU","ram":"RAM","disk":"Disk","year":"Year","wifi":"Wi-Fi MAC","issues":"Hardware issues"}
TABLES = ("workspace", "person", "laptop", "history", "command_log", "planning")
SCHEMA = """
CREATE TABLE workspace(id INTEGER PRIMARY KEY CHECK(id=1), uid TEXT NOT NULL UNIQUE);
CREATE TABLE person(id INTEGER PRIMARY KEY, first TEXT NOT NULL, last TEXT NOT NULL,
 upn TEXT NOT NULL UNIQUE COLLATE NOCASE, emails TEXT NOT NULL DEFAULT '[]', city TEXT NOT NULL DEFAULT '',
 employment TEXT NOT NULL CHECK(employment IN ('Employee','Non-employee','Unverified')),
 state TEXT NOT NULL CHECK(state IN ('Active','Left')), revision INTEGER NOT NULL DEFAULT 1);
CREATE TABLE laptop(id INTEGER PRIMARY KEY, hostname TEXT NOT NULL UNIQUE COLLATE NOCASE,
 serial TEXT NOT NULL DEFAULT '', country TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
 assignee INTEGER REFERENCES person(id), location TEXT NOT NULL DEFAULT '', vendor TEXT NOT NULL DEFAULT '',
 model TEXT NOT NULL DEFAULT '', cpu TEXT NOT NULL DEFAULT '', ram TEXT NOT NULL DEFAULT '',
 disk TEXT NOT NULL DEFAULT '', year TEXT NOT NULL DEFAULT '', wifi TEXT NOT NULL DEFAULT '', issues TEXT NOT NULL DEFAULT '',
 revision INTEGER NOT NULL DEFAULT 1);
CREATE INDEX laptop_assignee ON laptop(assignee);
CREATE TABLE history(id INTEGER PRIMARY KEY, laptop_id INTEGER REFERENCES laptop, person_id INTEGER REFERENCES person,
 time TEXT NOT NULL, actor TEXT NOT NULL, message TEXT NOT NULL, field TEXT NOT NULL DEFAULT '',
 pinned INTEGER NOT NULL DEFAULT 0, CHECK((person_id IS NULL) != (laptop_id IS NULL)));
CREATE INDEX laptop_history ON history(laptop_id,id);
CREATE INDEX person_history ON history(person_id,id);
CREATE TABLE command_log(id INTEGER PRIMARY KEY, uid TEXT NOT NULL UNIQUE, time TEXT NOT NULL,
 actor TEXT NOT NULL, command TEXT NOT NULL, outcome TEXT NOT NULL, result TEXT NOT NULL);
CREATE INDEX operator_commands ON command_log(actor,id);
PRAGMA user_version=1;
"""

COUNTRY_SCHEMA = """
ALTER TABLE command_log ADD COLUMN country TEXT NOT NULL DEFAULT '';
CREATE INDEX country_commands ON command_log(country,id);
CREATE TABLE planning(country TEXT PRIMARY KEY, unit_cents INTEGER NOT NULL DEFAULT 110000,
 extra_employees INTEGER NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 1);
PRAGMA user_version=2;
"""
SCHEMA_V2 = SCHEMA + COUNTRY_SCHEMA
ADD_CONTACT_PHONE = "ALTER TABLE person ADD COLUMN phone TEXT NOT NULL DEFAULT ''"
SCHEMA = SCHEMA_V2 + ADD_CONTACT_PHONE + ";\nPRAGMA user_version=3;"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CountryConnection(sqlite3.Connection):
    country: str


def connect(path, country="GR"):
    if country not in CITIES:
        raise ValueError("Select Greece (GR) or Bulgaria (BG).")
    db = sqlite3.connect(path, timeout=20, factory=CountryConnection)
    db.country=country
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    # These read-only views keep queries, exports and record lookups in the same country.
    db.executescript(f"""
        CREATE TEMP VIEW local_person AS SELECT * FROM main.person WHERE substr(upn,instr(upn,'@')+1) COLLATE NOCASE = '{UPN_DOMAINS[country]}';
        CREATE TEMP VIEW local_laptop AS SELECT * FROM main.laptop WHERE country='{country}';
        CREATE TEMP VIEW local_history AS SELECT * FROM main.history WHERE laptop_id IN (SELECT id FROM local_laptop)
            OR person_id IN (SELECT id FROM local_person);
        CREATE TEMP VIEW local_command_log AS SELECT * FROM main.command_log WHERE country='{country}';
        CREATE TEMP VIEW local_planning AS SELECT * FROM main.planning WHERE country='{country}';
    """)
    return db


def initialize(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 3:
        raise ValueError("This database uses another layout. Choose a new development database.")


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def record(db, kind, key):
    if kind not in ("laptop","person"):
        raise ValueError("Choose laptop or person.")
    selector = "id" if type(key) is int else ("hostname" if kind=="laptop" else "upn")
    row = db.execute(f"SELECT * FROM local_{kind} WHERE {selector}=?", (key,)).fetchone()
    if not row:
        raise ValueError(f"No {kind} matches {key!r}.")
    return dict(row)


def profile_fields(employment):
    contact = ("city", "emails", "phone")
    return contact if employment=="Employee" else ("first", "last", "upn", *contact)


def display(person):
    return f"{person['first'][:4]}. {person['last']}" if person["first"] and person["last"] else person["upn"]


def hardware_defaults(db, actor):
    cutoff = (datetime.now(timezone.utc)-timedelta(days=5)).isoformat(timespec="seconds")
    row = db.execute("""SELECT result FROM local_command_log WHERE actor=? AND time>=? AND outcome='Applied'
        AND json_extract(command,'$.type')='laptop.create' AND json_type(result,'$.hardware')='object' ORDER BY time DESC,id DESC LIMIT 1""",(actor,cutoff)).fetchone()
    return json.loads(row[0]).get("hardware",{}) if row else {}


def overview(db, actor):
    people = {r["id"]:dict(r) for r in db.execute("SELECT * FROM local_person ORDER BY last,first,upn")}
    laptops = sorted((dict(r) for r in db.execute("SELECT * FROM local_laptop")), key=lambda a: asset_sort_key(a["hostname"]))
    for p in people.values():
        p.update(profile_fields=profile_fields(p["employment"]),ad_managed=p["employment"]=="Employee",
                 classification_choices=("Unverified","Non-employee") if p["employment"]=="Unverified" else (),
                 name=display(p), country=db.country, emails=json.loads(p["emails"]), laptops=[], pins={})
    external={r["id"]:dict(r) for r in db.execute("""SELECT DISTINCT p.id,p.first,p.last,p.upn FROM person p
        JOIN local_laptop l ON l.assignee=p.id WHERE p.id NOT IN (SELECT id FROM local_person)""")}
    for p in external.values():
        p["name"]=display(p)
    abroad=dict(db.execute("""SELECT assignee,count(*) FROM laptop WHERE country<>? AND assignee IN
        (SELECT id FROM local_person) GROUP BY assignee""",(db.country,)))
    for a in laptops:
        p = people.get(a["assignee"]) or external.get(a["assignee"])
        a.update(assignee_name=p["name"] if p else "", upn=p["upn"] if p else "", pins={})
        if p and p["id"] in people:
            p["laptops"].append({"id":a["id"],"hostname":a["hostname"]})
    fleet = Fleet(db)
    documented = {row[0] for row in db.execute("""SELECT DISTINCT h.laptop_id FROM local_history h
        WHERE h.laptop_id IS NOT NULL AND (h.pinned=1 AND h.field IN ('status','location')
        OR (h.field='' AND h.message NOT IN ('Laptop purchased','Laptop updated','Retirement status consolidated')
          AND h.message NOT LIKE 'Laptop status changed to %' AND h.message NOT LIKE 'Laptop handed to %'
          AND h.message NOT LIKE 'Additional laptop verified;%'
          AND h.id > coalesce((SELECT max(v.id) FROM history v WHERE v.laptop_id=h.laptop_id
                   AND v.field='status' AND v.pinned=0),0)))""")}
    current_year = datetime.now().year
    for a in laptops:
        a.update(highlights=hardware_highlights(a["year"],a["ram"],current_year),
                 findings=laptop_findings(a,fleet,a["id"] in documented),cpu_class=cpu_class(a["cpu"]),
                 ram_label=capacity_label(a["ram"], keep_precision=True),disk_label=capacity_label(a["disk"]))
    for p in people.values():
        p["findings"]=person_findings(p,fleet)
    laptop_map = {a["id"]:a for a in laptops}
    for r in db.execute("SELECT * FROM local_history WHERE pinned=1 ORDER BY id"):
        item = people[r["person_id"]] if r["person_id"] else laptop_map[r["laptop_id"]]
        item["pins"].setdefault(r["field"],[]).append(f"{r['time']} · {r['message']}")
    for p in people.values():
        p["outside_assignments"]=abroad.get(p["id"],0)
        count = len(p["laptops"])+p["outside_assignments"]
        flags = []
        if p["state"]=="Active" and p["employment"]=="Employee" and not count:
            flags.append("Needs laptop")
        if p["state"]=="Left" and count:
            flags.append("Return due")
        if count>1:
            flags.append("Multiple laptops")
        if p["employment"]=="Unverified" or not all((p["city"],p["emails"],p["first"],p["last"])):
            flags.append("Profile incomplete")
        p["flags"]=flags
    return {"workspace_id":db.execute("SELECT uid FROM workspace").fetchone()[0],"laptops":laptops,"people":list(people.values()),"states":STATES,"country":db.country,"cities":{db.country:CITIES[db.country]},"labels":LABEL,
            "hardware":HARDWARE,"page_size":PAGE_SIZE,"defaults":hardware_defaults(db,actor),"first_status":STATES[0],
            "person_fields":profile_fields("Non-employee"),"person_states":("Active","Left")}


def page(db, kind, key, number):
    number = max(1, int(number))
    if kind == "log":
        table, where, args = "local_command_log","",()
    else:
        ident = record(db,kind,key)["id"]
        table, where, args = "local_history",f"WHERE {kind}_id=?",(ident,)
    size = PAGE_SIZE
    total = db.execute(f"SELECT count(*) FROM {table} {where}",args).fetchone()[0]
    number = min(number,max(1,(total+size-1)//size))
    order="time DESC,id DESC" if kind=="log" else "id DESC"
    rows = db.execute(f"SELECT * FROM {table} {where} ORDER BY {order} LIMIT ? OFFSET ?",(*args,size,(number-1)*size))
    return {"rows":[dict(r) for r in rows],"total":total,"page":number,"size":size}
