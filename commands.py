"""All application mutations enter through execute(). Individual handlers share one SQLite transaction."""
import json
import re
import sqlite3
import uuid
from validation import COUNTRY_ADJECTIVES, COUNTRY_NAMES, Fleet, laptop_findings, person_findings, serial_key
from bi import inputs as planning_inputs
from settings import EXTRA_EMAIL_DOMAIN, UPN_DOMAINS, address_domain, country_for_upn
from inventory import LEGACY_RETIREMENT, canonical_status, ADD_CONTACT_PHONE, COUNTRY_SCHEMA, SCHEMA, initialize, CITIES, HARDWARE, LABEL, LAPTOP, PERSON, STATES, compact, display, hardware_defaults, now, profile_fields, record

class Conflict(ValueError):
    pass


class VerifyAssignment(Conflict):
    def __init__(self, names, upn, hostname):
        self.verification = {"also_holds": names, "upn": upn, "hostname": hostname}
        super().__init__(f"{upn} already holds {', '.join(names)}. Verify the additional assignment of {hostname}.")


class ReviewRequired(Conflict):
    def __init__(self, subject, messages):
        self.verification = {"subject":subject, "messages":messages, "acknowledge":[subject,*messages]}
        super().__init__(subject + ": " + " ".join(messages))


def confirm(data, subject, messages):
    if messages and data.get("acknowledge") != [subject,*messages]:
        raise ReviewRequired(subject, messages)


def string(value):
    if not isinstance(value,str):
        raise ValueError("Text fields require a string.")
    return value.strip()


def address(value, domains):
    value=string(value).lower()
    expected=" or ".join("@"+d for d in domains)
    if not value:
        raise ValueError(f"No address was entered. Enter one ending in {expected}.")
    if address_domain(value) not in domains:
        raise ValueError(f"'{value}' is not an address ending in {expected}, so it cannot be stored here. (Hint: check the spelling and the domain.)")
    return value


def short(value):
    value=string(value)
    if len(value)>1000:
        raise ValueError("Keep each short comment within 1,000 characters.")
    return value


def history(db, kind, ident, actor, message, field="", pinned=False):
    db.execute(f"INSERT INTO history({kind}_id,time,actor,message,field,pinned) VALUES(?,?,?,?,?,?)",
               (ident,now(),actor,message,field,int(pinned)))


def formatted(db, key, value):
    if key=="assignee" and value:
        p=db.execute("SELECT first,last,upn FROM person WHERE id=?",(value,)).fetchone()
        return f"{display(p)} ({p['upn']})"
    if key=="emails" and value:
        return ", ".join(json.loads(value))
    return str(value or "—")


def save(db,kind,old,values,actor,action,note):
    changes={k:v for k,v in values.items() if old.get(k)!=v}
    if not old:
        keys=list(values)
        ident=db.execute(f"INSERT INTO {kind}({','.join(keys)}) VALUES({','.join('?' for _ in keys)})",
                         tuple(values.values())).lastrowid
    else:
        ident=old["id"]
        if changes:
            setters=", ".join(k+"=?" for k in changes)
            db.execute(f"UPDATE {kind} SET {setters},revision=revision+1 WHERE id=?",(*changes.values(),ident))
    if changes or note:
        history(db,kind,ident,actor,action)
    for k,v in changes.items():
        db.execute(f"UPDATE history SET pinned=0 WHERE {kind}_id=? AND field=? AND pinned=1",(ident,k))
        if old or v not in ("",None,"[]"):
            history(db,kind,ident,actor,f"{LABEL[k]}: {formatted(db,k,old.get(k))} → {formatted(db,k,v)}",k)
    if note:
        history(db,kind,ident,actor,short(note))
    return ident


def fields(data,allowed):
    unknown=set(data)-set(allowed)
    if unknown:
        raise ValueError("Unknown field(s): "+", ".join(sorted(unknown)))


def original(db,kind,data,creating):
    if creating:
        return {}
    old=record(db,kind,data.get("target"))
    if type(data.get("revision")) is not int or data["revision"]!=old["revision"]:
        raise Conflict(f"Read the current {kind} revision and retry.")
    return old


def person(db,op,data,actor,source):
    importing=source in ("AD","Workbook","People CSV")
    creating=op=="create"
    old=original(db,"person",data,creating)
    fields(data,(*PERSON,"target","revision","note","acknowledge"))
    values={k:old.get(k,"") for k in PERSON}
    values.update({k:string(v) for k,v in data.items() if k in PERSON and k!="emails"})
    other=country_for_upn(values["upn"])
    if other and other!=db.country:
        raise ValueError(f"{values['upn']} is a {COUNTRY_ADJECTIVES[other]} address, but this workspace is {COUNTRY_NAMES[db.country]}. (Hint: create this person in the {COUNTRY_NAMES[other]} workspace.)")
    values["upn"]=address(values["upn"],(UPN_DOMAINS[db.country],))
    if not old:
        values["employment"]=data.get("employment","Non-employee")
        values["state"]=data.get("state","Active")
    if values["employment"] not in ("Employee","Non-employee","Unverified") or values["state"] not in ("Active","Left"):
        raise ValueError("Invalid employment type or company status.")
    ad_owned=set(PERSON)-set(profile_fields("Employee"))
    if source!="AD" and ((old.get("employment")=="Employee" and any(values[k]!=old[k] for k in ad_owned))
                         or (values["employment"]=="Employee" and old.get("employment")!="Employee")):
        raise ValueError("Use the AD employee CSV to create an employee or change AD-managed identity or company status.")
    if values["employment"]=="Unverified" and old.get("employment")!="Unverified" and source!="Workbook":
        raise ValueError("Only unmatched workbook assignees can be unverified.")
    if "emails" in data:
        if not isinstance(data["emails"],list):
            raise ValueError("emails must be an array.")
        values["emails"]=compact(list(dict.fromkeys(address(v,(EXTRA_EMAIL_DOMAIN,)) for v in data["emails"])))
    else:
        values["emails"]=old.get("emails","[]")
    allowed=CITIES[db.country]
    if values["city"] and values["city"] not in allowed:
        raise ValueError("Choose "+ " or ".join(allowed)+" for this UPN.")
    needs_complete_profile=not importing and (not old or any(k in data for k in ("first","last","city","emails","employment")))
    if needs_complete_profile or (source=="People CSV" and values["employment"]=="Non-employee"):
        if not all((values["first"],values["last"],values["city"],json.loads(values["emails"]))):
            raise ValueError(f"Enter first and last names, a city, and at least one @{EXTRA_EMAIL_DOMAIN} address.")
    if source=="AD" and not all((values["first"],values["last"])):
        raise ValueError("The AD employee CSV requires first and last names.")
    if creating or any(old.get(k)!=values[k] for k in ("upn","emails","state","first","last")):
        fleet=Fleet(db)
        person_view={**values,"id":old.get("id"),"emails":json.loads(values["emails"])}
        messages=[f["message"] for f in person_findings(person_view,fleet)
                  if f["code"] in ("shared_email","similar_name") and
                  (creating or any(values.get(k)!=old.get(k) for k in f["fields"]))]
        if values["state"]=="Left" and old.get("state")=="Active" and fleet.holdings[old["id"]]:
            messages.append("Departure leaves these laptops outstanding: "+", ".join(fleet.holdings[old["id"]])+".")
        confirm(data,values["upn"],messages)
    action="Person joined" if creating and values["state"]=="Active" else "Person recorded" if creating else "Person updated"
    if old and old["state"]!=values["state"]:
        action="Person left" if values["state"]=="Left" else "Person rejoined"
    ident=save(db,"person",old,values,actor,action,data.get("note",""))
    return {"id":ident,"upn":values["upn"]}


def laptop(db,op,data,actor,source):
    creating=op=="create"
    old=original(db,"laptop",data,creating)
    fields(data,(*LAPTOP,"target","revision","note","also_holds","acknowledge"))
    vals={k:old.get(k,"") for k in LAPTOP}
    if creating:
        vals.update(status=STATES[0],assignee=None,country=db.country)
        if not source:
            vals.update(hardware_defaults(db,actor))
    vals.update({k:string(v) for k,v in data.items() if k in LAPTOP and k!="assignee"})
    vals["hostname"]=vals["hostname"].upper()
    vals["status"]=canonical_status(vals["status"])
    if not vals["hostname"]:
        raise ValueError("Enter a hostname. It is the laptop’s asset tag.")
    if vals["status"] not in STATES:
        raise ValueError("Choose a valid laptop status: "+", ".join(STATES)+".")
    if vals["country"] != db.country:
        raise ValueError(f"The laptop country must match the selected country ({db.country}).")
    if "assignee" in data:
        target=data["assignee"]
        if isinstance(target,str) and target:
            holder=db.execute("SELECT id FROM person WHERE upn=?",(target,)).fetchone()
            if not holder:
                raise ValueError(f"No person with the UPN {target} exists in the database, so the laptop cannot be assigned to them. (Hint: create or import this person first, in their own country.)")
            vals["assignee"]=holder["id"]
        else:
            vals["assignee"]=record(db,"person",target)["id"] if target else None
    if vals["status"] in ("RECEIVED","FREE","RETIRED"):
        if data.get("assignee"):
            raise ValueError("Choose AT_USER to hand a laptop to a person.")
        vals["assignee"]=None
    if vals["status"]=="FREE" and old.get("status")!="FREE":
        vals["location"]=""
    if vals["status"]=="AT_USER" and not vals["assignee"] and (not old or old["status"]!="AT_USER" or old["assignee"]):
        raise ValueError("Select the person receiving this laptop.")
    if vals["status"]=="RETIRED" and vals["status"]!=old.get("status") and not short(data.get("note","")):
        raise ValueError("Add a short reason for decommissioning.")
    changed=old.get("assignee")!=vals["assignee"]
    if changed and vals["assignee"]:
        p=db.execute("SELECT id,state,upn FROM person WHERE id=?",(vals["assignee"],)).fetchone()
        if p["state"]!="Active":
            raise ValueError("This person has left the company.")
    fleet=Fleet(db)
    findings=laptop_findings({**vals,"id":old.get("id")},fleet,bool(data.get("note")))
    edited={k for k in LAPTOP if vals[k]!=old.get(k)}
    for f in findings:
        guard_fields=["serial"] if f["code"]=="serial_duplicate" else f["fields"]
        if f["level"]=="error" and edited.intersection(guard_fields):
            raise ValueError(f"{vals['hostname']}: {f['message']}")
    if changed and vals["assignee"]:
        held=[name for name in fleet.holdings[vals["assignee"]] if name!=old.get("hostname")]
        if held and data.get("also_holds")!=held:
            raise VerifyAssignment(held,p["upn"],vals["hostname"])
    messages=[]
    previous=fleet.people.get(old.get("assignee"))
    recipient=fleet.people.get(vals["assignee"])
    if previous and changed:
        if recipient:
            messages.append(f"Transfer from {previous['upn']} to {recipient['upn']}.")
        elif vals["status"]=="RETIRED":
            messages.append(f"Retirement closes the outstanding assignment to {previous['upn']}. Verify the reason and custody.")
        else:
            messages.append(f"Confirm physical return from {previous['upn']} before releasing the assignment to {vals['status']}.")
    if old.get("status")=="RETIRED" and "status" in edited:
        if not short(data.get("note","")):
            raise ValueError("Give a reason for returning a retired laptop to use.")
        messages.append(f"Return retired laptop to {vals['status']}.")
    if not creating:
        for k in ("hostname","serial","cpu","model"):
            if k in edited and old.get(k):
                messages.append(f"{LABEL[k]}: {old[k]} → {vals[k] or '(blank)'}.")
    handover=bool(recipient and (changed or "status" in edited))
    missing=[]
    for f in findings:
        code=f["code"]
        if handover and (code=="serial_missing" or code.startswith("missing_")):
            missing.extend(f["fields"])
        elif ((code in ("major_issue","cross_country") and (handover or edited.intersection(f["fields"])))
              or (code in ("similar_host","unusual_disk","model_disk") and edited.intersection(f["fields"]))):
            messages.append(f["message"])
    if missing:
        messages.append("Verify handover with missing "+", ".join(missing)+".")
    if recipient and (handover or messages):
        subject=f"{vals['hostname']} · {recipient['upn']}"
        if handover and any(v["id"]!=recipient["id"] for v in fleet.names.get((recipient["first"][:4].casefold(),recipient["last"].casefold()),())):
            messages.append("Another person shares this display name. Verify the selected UPN.")
    else:
        subject=vals["hostname"]
    confirm(data,subject,messages)
    action="Laptop purchased" if creating else "Laptop updated"
    if not creating and vals["status"]!=old["status"]:
        action=f"Laptop status changed to {vals['status']}"
    if changed and vals["assignee"]:
        action="Laptop handed to "+formatted(db,"assignee",vals["assignee"])
    ident=save(db,"laptop",old,vals,actor,action,data.get("note",""))
    if changed:
        for pid,verb in ((old.get("assignee"),"Released"),(vals["assignee"],"Received")):
            if pid:
                history(db,"person",pid,actor,f"{verb} {vals['hostname']}")
                if data.get("note"):
                    history(db,"person",pid,actor,short(data["note"]))
        if data.get("also_holds") and vals["assignee"]:
            msg="Additional laptop verified; also holds "+", ".join(data["also_holds"])
            history(db,"laptop",ident,actor,msg)
            history(db,"person",vals["assignee"],actor,msg+" · "+vals["hostname"])
    result={"id":ident,"hostname":vals["hostname"]}
    if creating and not source:
        result["hardware"]={k:vals[k] for k in HARDWARE}
    return result


def add_comment(db,data,actor):
    fields(data,("kind","target","revision","field","text"))
    kind=data.get("kind")
    obj=original(db,kind,data,False)
    field=data.get("field","")
    if field and field not in (LAPTOP if kind=="laptop" else PERSON):
        raise ValueError("Unknown field for this record.")
    message=short(data.get("text",""))
    if not message:
        raise ValueError("Enter a short comment.")
    history(db,kind,obj["id"],actor,message,field,bool(field))
    return {"id":obj["id"]}


def log(db,actor,cmd,outcome,result,country=None):
    db.execute("INSERT INTO command_log(uid,time,actor,command,outcome,result,country) VALUES(?,?,?,?,?,?,?)",
               (uuid.uuid4().hex,now(),actor,compact(cmd),outcome,compact(result),db.country if country is None else country))


def normalize_retirements(db,actor,*,restored_country_only=False):
    table="local_laptop" if restored_country_only else "laptop"
    rows=db.execute(f"SELECT * FROM {table} WHERE upper(trim(status)) IN (?,?)",LEGACY_RETIREMENT).fetchall()
    for row in rows:
        old=dict(row)
        save(db,"laptop",old,{"status":"RETIRED","assignee":None},actor,"Retirement status consolidated","")
        if old["assignee"]:
            history(db,"person",old["assignee"],actor,"Released "+old["hostname"])
        log(db,actor,{"type":"workspace.normalize_retirement","data":{"hostname":old["hostname"],"previous":old["status"]}},
            "Applied",{"id":old["id"],"status":"RETIRED"},country=old["country"])


def update_plan(db,data):
    fields(data,("unit_cost","extra_employees","revision"))
    cents,employees=planning_inputs(data.get("unit_cost"),data.get("extra_employees"))
    revision=data.get("revision")
    if type(revision) is not int or not db.execute(
        "UPDATE planning SET unit_cents=?,extra_employees=?,revision=revision+1 WHERE country=? AND revision=?",
        (cents,employees,db.country,revision)).rowcount:
        raise Conflict("The planning inputs changed. Reload the BI page before saving.")
    return {"unit_cents":cents,"extra_employees":employees,"revision":revision+1}


def dispatch(db,cmd,actor,source=None):
    if not isinstance(cmd,dict) or set(cmd)!={"type","data"} or not isinstance(cmd["data"],dict):
        raise ValueError('Each command needs exactly "type" and "data" (an object).')
    name=cmd["type"]
    if name in ("laptop.create","laptop.update","person.create","person.update"):
        kind,op=name.split(".")
        return (laptop if kind=="laptop" else person)(db,op,cmd["data"],actor,source)
    if name=="bi.update":
        return update_plan(db,cmd["data"])
    if name=="comment.add":
        return add_comment(db,cmd["data"],actor)
    raise ValueError(f"Unknown command: {name}")


def execute(db,commands,actor,apply_file=None,preview=False,bootstrap=False):
    if not isinstance(commands,list) or not commands or len(commands)>50000:
        raise ValueError("Supply between 1 and 50,000 commands.")
    db.execute("BEGIN IMMEDIATE")
    results=[]
    try:
        if bootstrap:
            if commands != [{"type":"workspace.initialize","data":{}}]:
                raise ValueError("Invalid startup command.")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                for statement in SCHEMA.split(";"):
                    if statement.strip():
                        db.execute(statement)
                db.execute("INSERT INTO workspace VALUES(1,?)",(uuid.uuid4().hex,))
                log(db,actor,commands[0],"Applied",{"schema":3})
            elif db.execute("PRAGMA user_version").fetchone()[0]==1:
                for statement in COUNTRY_SCHEMA.split(";"):
                    if statement.strip():
                        db.execute(statement)
                db.create_function("upn_country",1,country_for_upn,deterministic=True)
                db.execute("""UPDATE command_log SET country=coalesce(CASE
                    WHEN json_extract(command,'$.type') LIKE 'laptop.%' THEN coalesce(
                        (SELECT l.country FROM laptop l WHERE l.id=json_extract(command_log.result,'$.id')),
                        json_extract(command,'$.data.country'))
                    WHEN json_extract(command,'$.type') LIKE 'person.%' THEN upn_country(coalesce(
                        (SELECT p.upn FROM person p WHERE p.id=json_extract(command_log.result,'$.id')),
                        json_extract(command,'$.data.upn'))) END,'')""")
            if db.execute("PRAGMA user_version").fetchone()[0]==2:
                db.execute(ADD_CONTACT_PHONE)
                db.execute("PRAGMA user_version=3")
            db.executemany("INSERT OR IGNORE INTO planning(country) VALUES(?)",[(c,) for c in CITIES])
            initialize(db)
            normalize_retirements(db,actor)
            db.commit()
            return []
        for command in commands:
            if isinstance(command,dict) and command.get("type")=="import.apply" and apply_file:
                if set(command)!={"type","data"} or not isinstance(command["data"],dict):
                    raise ValueError("import.apply requires a data object.")
                result=apply_file(db,command["data"],actor)
            else:
                result=dispatch(db,command,actor)
            results.append(result)
            if not preview:
                log(db,actor,command,"Applied",result)
        if preview:
            db.rollback()
        else:
            db.commit()
    except (ValueError,TypeError,KeyError,PermissionError,sqlite3.IntegrityError) as exc:
        db.rollback()
        if not preview and not bootstrap:
            for i,cmd in enumerate(commands[:len(results)+1]):
                log(db,actor,cmd,"Rolled back" if i<len(results) else "Rejected",{"error":str(exc)})
            db.commit()
        if isinstance(exc,sqlite3.IntegrityError):
            raise ValueError("The hostname or UPN already exists, or the referenced record is invalid.") from exc
        raise
    except BaseException:
        db.rollback()
        raise
    return results


def parse_commands(text):
    decoder=json.JSONDecoder()
    commands=[]
    text=text.decode("utf-8-sig").strip()
    while text:
        obj,end=decoder.raw_decode(text)
        commands.extend(obj if isinstance(obj,list) else [obj])
        text=text[end:].lstrip()
    return commands


PROMPT = """LaptopList manages laptops (hostname = asset tag) and people (UPN = identity); use a person's UPN or numeric ID and a laptop's hostname or numeric ID. Display names use the first four letters of the first name followed by a period and the surname.
Choose one country for every API request using the country=GR or country=BG query parameter. Stay in that country for lookups, commands and imports. bi.update takes unit_cost (EUR), extra_employees (whole number) and revision from GET /api/bi.
GET /api/overview for current values, revisions, choices and assignment counts. POST /api/commands with X-LaptopList: 1. Send one JSON object, an array, or whitespace-separated objects. Commands in one request are atomic. Inspect a rejected command before retrying.
laptop.create: hostname required; status defaults to RECEIVED. Optional fields: serial, country (GR/BG), vendor, model, cpu, ram, disk, year, wifi, location, issues, assignee, note. Only reusable hardware specifications default from your last creation within five days.
laptop.update: target, revision, changed fields, optional note. Status choices: RECEIVED, FREE, AT_USER, IN_SERVICE, SPECIAL_USE, NOT4USER, RETIRED. AT_USER requires an active person; FREE releases the assignee and clears location. RETIRED requires a reason in note. For an additional assignment, obtain explicit human verification, then send also_holds with the exact ordered list of current hostnames from the verification response. Never automatically acknowledge this.
person.create: manually create a Non-employee with first, last, upn, city and emails (array). The optional phone field is a contact number stored as text, including its calling code. Use the configured UPN domain for the country and the configured domain for additional email addresses. GR cities: Athens or Thessaloniki. BG city: Sofia.
person.update: target, revision, changed fields, optional note. phone can be updated or cleared for any person. state is Active or Left. Marking someone Left preserves outstanding laptops for follow-up. Employee identity, membership and lifecycle are managed by the AD employee CSV. Unverified workbook identities can be completed manually as non-employees or matched by the AD import.
comment.add: kind (person or laptop), target, revision, text (up to 1000 characters), optional field. Field comments stop displaying beside a value when it changes. All history remains.
Inspect field-level findings in overview. Valid serials are unique across the fleet. Unknown serial is an empty string. Resolve blocking errors before submitting. If a response contains verification.acknowledge, show its subject and messages to the operator. Only after explicit confirmation resend the same command with the exact acknowledge array in data. Multiple laptops also require also_holds. Reopening RETIRED needs a reason.
import.apply: token from a reviewed file preview, verified checks from the operator. Device comparisons are read-only and transient. Administrative restore requires an authorized session.
Examples:
{"type":"laptop.create","data":{"hostname":"DEMO-001","country":"GR","ram":"32 GB"}}
{"type":"laptop.update","data":{"target":"DEMO-001","revision":1,"status":"AT_USER","assignee":"fixture-demo-user@gr.example","note":"Handed over in Athens"}}
{"type":"comment.add","data":{"kind":"laptop","target":"DEMO-001","revision":2,"field":"assignee","text":"Handover receipt filed"}}
"""
