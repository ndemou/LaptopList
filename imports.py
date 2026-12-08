"""Translate user-selected files into domain commands; preview and reconciliation never persist source files."""
import csv
import io
import json
import re
import zipfile
from collections import Counter
from openpyxl import load_workbook
from inventory import canonical_status, LABEL, LAPTOP, PERSON, compact
from commands import address, dispatch, log, VerifyAssignment, ReviewRequired, Conflict
from settings import EXTRA_EMAIL_DOMAIN, UPN_DOMAINS, address_domain, country_for_upn
from validation import serial_key

MAIN = {"hostname":"PC-NAME","serial":"SN","status":"STATUS","assignee":"User","country":"Cntr","location":"Location",
        "model":"MODEL","vendor":"Vendor","cpu":"CPU","disk":"D","ram":"R","year":"Year","issues":"HW issues",
        "wifi":"WiFi Mac Addr","comment":"Comments"}
ARCHIVE = {"hostname":"PC-NAME","serial":"S/N","model":"MODEL","vendor":"Vendor","year":"Έτος κατασκ.",
           "cpu":"Processor","disk":"Disk","ram":"RAM","comment":"Σχόλιο"}


def key(value):
    return "".join(c for c in str(value or "").lower() if c.isalnum())


def sheet_values(sheet):
    sheet.reset_dimensions()
    return sheet.values


def rows(values):
    values=iter(values)
    names=[key(v) for v in next(values,())]
    for line in values:
        row={k:str(v).strip() if v is not None else "" for k,v in zip(names,line) if k}
        if any(row.values()):
            yield row


def val(r,*names):
    return next((r[key(n)] for n in names if r.get(key(n))),"")


def directory_left(enabled,ou):
    truth=enabled.lower()
    if truth and truth not in ("true","false","1","0","yes","no","enabled","disabled"):
        raise ValueError(f"Unrecognized AD Enabled value: {enabled}")
    return truth in ("false","0","no","disabled") or bool(re.search(r"(?:^|[,/\\])\s*(?:OU=)?Leavers(?:$|[,/\\])",ou,re.I))


def email_list(value):
    return [v.strip() for v in re.split("[;,|]",value) if v.strip()]


def read_file(filename,raw):
    if filename.lower().endswith(".xlsx"):
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if sum(i.file_size for i in archive.infolist())>180_000_000:
                raise ValueError("Workbook too large; export one sheet as CSV.")
        return load_workbook(io.BytesIO(raw),read_only=True,data_only=True,keep_links=False)
    if not filename.lower().endswith((".csv",".tsv",".txt")):
        raise ValueError("Choose CSV, TSV or XLSX.")
    text=raw.decode("utf-16") if raw.startswith((b"\xff\xfe",b"\xfe\xff")) else raw.decode("utf-8-sig")
    lines=[line for line in text.splitlines(keepends=True) if not line.startswith("#TYPE ")]
    try:
        dialect=csv.Sniffer().sniff("".join(lines[:10]),delimiters=",;\t")
    except csv.Error:
        dialect=csv.excel
    parsed=list(rows(csv.reader(lines,dialect)))
    for r in parsed:
        if r.get("workspaceid"):
            for k,v in r.items():
                if len(v)>1 and v[0]=="'" and v[1] in "=+-@'\r\n\t":
                    r[k]=v[1:]
    return parsed


def legacy_rows(book):
    using={}
    names={}
    if "FullEmpl" in book.sheetnames:
        for r in rows(sheet_values(book["FullEmpl"])):
            names[val(r,"UPN").lower()]=val(r,"Display Name")
    for sheet,state in (("main",""),("List for Makris TRASHED","RETIRED"),("TRASHED","RETIRED")):
        if sheet not in book.sheetnames:
            continue
        for r in rows(sheet_values(book[sheet])):
            spec=ARCHIVE if sheet=="TRASHED" else MAIN
            a={k:val(r,h) for k,h in spec.items()}
            host=a["hostname"].upper()
            if not host:
                continue
            if host in using:
                if a["serial"].upper()!=using[host]["serial"].upper():
                    raise ValueError(f"Two serial numbers for {host}. Resolve this workbook row before import.")
                if state=="RETIRED":
                    using[host].update(status=state,assignee="")
                continue
            a["status"]=state or a["status"].upper() or "RECEIVED"
            if state:
                a["assignee"]=""
            if sheet=="TRASHED":
                a["country"]=val(r,"Owner").upper()
                if a["country"] not in ("BG","GR"):
                    a["country"]=""
            using[host]=a
    return list(using.values()),names


def mapped_file(mode,name,raw):
    book=read_file(name,raw)
    if isinstance(book,list):
        return book,None
    try:
        if mode=="inventory" and "main" in book.sheetnames and "Inventory" not in book.sheetnames:
            return legacy_rows(book)
        sheet={"inventory":"Inventory","people":"People"}.get(mode)
        return list(rows(sheet_values(book[sheet] if sheet in book.sheetnames else book.active))),None
    finally:
        book.close()


def upsert(db,kind,target,values,revision=None,record_id=None):
    col="hostname" if kind=="laptop" else "upn"
    selector="id" if record_id else col
    old=db.execute(f"SELECT * FROM local_{kind} WHERE {selector}=?",(record_id or target,)).fetchone()
    if record_id and not old:
        raise Conflict(f"Record {record_id} no longer exists.")
    if old:
        data={k:v for k,v in values.items() if (compact(v) if k=="emails" else v)!=old[k]}
        if "assignee" in data:
            ref=db.execute("SELECT id FROM person WHERE upn=?",(data["assignee"],)).fetchone()
            if (ref[0] if ref else None)==old["assignee"] and (ref or not data["assignee"]):
                del data["assignee"]
        if not data:
            return None
        if revision and str(old["revision"])!=str(revision):
            raise Conflict(f"{target} changed since export. Download a fresh copy.")
        data.update(target=old["id"],revision=old["revision"])
        return {"type":kind+".update","data":data}
    return {"type":kind+".create","data":values.copy()}


def plan(db,mode,name,raw,scope,complete):
    if mode=="employees" and not name.lower().endswith(".csv"):
        raise ValueError("Use a CSV exported from Active Directory.")
    source_rows,names=mapped_file(mode,name,raw)
    if not source_rows:
        raise ValueError("No data rows found.")
    cmds=[]
    review=[]
    summary=Counter()
    seen=set()
    source={"employees":"AD","people":"People CSV","inventory":"Inventory"}[mode]
    if names is not None:
        source="Workbook"
    if scope!=db.country:
        raise ValueError("Use the selected country's import scope.")
    included=0
    identifiers={}
    serial_rows={}
    for index,r in enumerate(source_rows,2):
        if mode=="employees":
            upn=address(val(r,"UserPrincipalName","UPN"),UPN_DOMAINS.values())
            if country_for_upn(upn)!=scope:
                summary["Other country · skipped"]+=1
                continue
            enabled=val(r,"Enabled","AccountEnabled")
            ou=val(r,"DistinguishedName","OU")
            data={"upn":upn,"first":val(r,"GivenName","First name"),"last":val(r,"Surname","Last name"),
                  "state":"Left" if directory_left(enabled,ou) else "Active","employment":"Employee"}
            city=val(r,"City","l")
            if city:
                data["city"]=city.title()
            mails=email_list(val(r,"proxyAddresses","Additional emails"))+email_list(val(r,"mail","EmailAddress"))
            addresses=[mail.rsplit(":",1)[-1].lower() for mail in mails]
            extras=[mail for mail in addresses if address_domain(mail)==EXTRA_EMAIL_DOMAIN]
            if extras:
                data["emails"]=list(dict.fromkeys(extras))
            kind,target="person",upn
        elif mode=="people":
            data={k:r[key(LABEL[k])] for k in PERSON if key(LABEL[k]) in r}
            if "emails" in data:
                data["emails"]=email_list(data["emails"])
            target=address(data.get("upn",""),UPN_DOMAINS.values())
            if country_for_upn(target)!=scope:
                summary["Other country · skipped"]+=1
                continue
            kind="person"
        else:
            data=r.copy() if names is not None else {k:r[key(LABEL[k])] for k in LAPTOP if key(LABEL[k]) in r}
            if "country" in data and data["country"].upper()!=scope:
                if not data["country"]:
                    summary["Country missing · skipped"]+=1
                else:
                    summary["Other country · skipped"]+=1
                continue
            data["country"]=scope
            if "status" in data:
                data["status"]=canonical_status(data["status"])
            note=data.pop("comment","") or val(r,"Lifecycle note")
            target=data.get("hostname","").upper()
            if not target:
                raise ValueError(f"Row {index} requires a hostname.")
            key_serial=serial_key(data.get("serial"))
            existing=db.execute("SELECT id,serial,status,assignee FROM local_laptop WHERE hostname=?",(target,)).fetchone()
            if key_serial:
                previous=serial_rows.get(key_serial)
                unchanged=bool(existing and serial_key(existing["serial"])==key_serial)
                if previous and previous[0]!=target and not (unchanged and previous[2]):
                    raise ValueError(f"Rows {previous[1]} and {index}: {previous[0]} and {target} share serial {key_serial}.")
                serial_rows[key_serial]=(target,index,unchanged)
                if not unchanged:
                    conflicts=db.execute("SELECT hostname FROM laptop WHERE upper(trim(serial))=? AND hostname<>? AND id<>?",
                                         (key_serial,target,int(val(r,"Record ID") or 0))).fetchall()
                    if conflicts:
                        raise ValueError(f"Row {index}, {target}: serial {key_serial} belongs to {', '.join(c[0] for c in conflicts)}.")
            if names is not None and data.get("status")=="AT_USER" and not data.get("assignee") and not (existing and existing["status"]=="AT_USER" and not existing["assignee"]):
                review.append(f"{target}: missing assignee for AT_USER. Row pending correction.")
                continue
            if names is not None and data.get("assignee"):
                upn=address(data["assignee"],UPN_DOMAINS.values())
                known=db.execute("SELECT 1 FROM person WHERE upn=?",(upn,)).fetchone()
                if not known and country_for_upn(upn)!=scope:
                    review.append(f"{target}: import the holder {upn} in their home country first. This row remains pending.")
                    continue
                if not known and upn not in seen:
                    # An inventory assignment cannot establish employee status, names or city.
                    seen.add(upn)
                    first,_,last=names.get(upn,"").partition(" ")
                    cmds.append({"type":"person.create","data":{"upn":upn,"first":first,"last":last,"employment":"Unverified"}})
            kind="laptop"
        included+=1
        if target.casefold() in seen:
            raise ValueError(f"Duplicate identifier {target}: row {index} conflicts with {identifiers.get(target.casefold(), 'an earlier row')}.")
        identifiers[target.casefold()]=index
        seen.add(target.casefold())
        record_id=val(r,"Record ID") if mode!="employees" else ""
        if record_id and val(r,"Workspace ID")!=db.execute("SELECT uid FROM workspace").fetchone()[0]:
            raise Conflict("This row belongs to another workspace. Use its SQLite backup for a full restore.")
        cmd=upsert(db,kind,target,data,val(r,"Revision"),record_id)
        if cmd:
            if kind=="laptop" and (note or (names is not None and data.get("status")=="RETIRED")):
                cmd["data"]["note"]=note or "Decommissioned in source inventory"
            cmds.append(cmd)
        else:
            summary["Unchanged"]+=1
    if not included and (not review or mode=="employees"):
        raise ValueError("The file contains no records for the selected country.")
    if mode=="employees" and complete:
        for p in db.execute("SELECT * FROM local_person WHERE employment='Employee' AND state='Active' ORDER BY upn"):
            if p["upn"] not in seen:
                cmds.append({"type":"person.update","data":{"target":p["upn"],"revision":p["revision"],"state":"Left",
                                                            "note":"Absent from the confirmed complete AD employee roster"}})
    return source,cmds,dict(summary),review


def apply_plan(db,cmds,source,actor,approvals,preview):
    checks=[]
    counts=Counter()
    if source=="AD":
        departures=[]
        for cmd in cmds:
            if cmd["type"]=="person.update" and cmd["data"].get("state")=="Left":
                target=cmd["data"]["target"]
                record=db.execute("SELECT id FROM local_person WHERE (id=? OR upn=?) AND state='Active'",(target,target)).fetchone()
                if record:
                    departures.append(record)
        active=db.execute("SELECT count(*) FROM local_person WHERE employment='Employee' AND state='Active'").fetchone()[0]
        if len(departures)>=3 and (len(departures)>=10 or len(departures)*5>=active):
            affected=sum(db.execute("SELECT count(*) FROM laptop WHERE assignee=?",(p["id"],)).fetchone()[0] for p in departures)
            subject=f"{db.country} AD roster"
            message=f"{len(departures)} departures, {affected} outstanding laptops. Verify roster scope and export date."
            check=ReviewRequired(subject,[message]).verification
            if not preview and check not in approvals:
                raise Conflict(message+" Review and confirm the preview.")
            checks.append(check)
    for cmd in cmds:
        args=cmd["data"].copy()
        current={"type":cmd["type"],"data":args}
        while True:
            try:
                result=dispatch(db,current,actor,source)
                break
            except (VerifyAssignment,ReviewRequired) as exc:
                check=exc.verification
                if not preview and check not in approvals:
                    raise
                prop="also_holds" if "also_holds" in check else "acknowledge"
                if args.get(prop)==check[prop]:
                    raise
                checks.append(check)
                args[prop]=check[prop]
        counts[cmd["type"]]+=1
        if not preview:
            log(db,actor,current,"Applied",{**result,"source":source})
    return dict(counts),checks
