"""Compare one device export with current laptops in memory."""
from collections import Counter, defaultdict
from imports import mapped_file, val, directory_left
from inventory import overview
from validation import serial_key as serial, finding

def host(value):
    return value.upper().rstrip("$").split(".",1)[0].strip()


def compare(db,source,scope,name,raw):
    if source not in ("ServiceNow","Intune","AD computers","Repair tickets"):
        raise ValueError("Select a device export source.")
    rows,_=mapped_file("device",name,raw)
    data=overview(db,"")
    laptops={a["id"]:a for a in data["laptops"]}
    directory=defaultdict(set)
    for p in data["people"]:
        for alias in [p["upn"],p["first"]+" "+p["last"],*p["emails"]]:
            if alias.strip():
                directory[alias.strip().casefold()].add(p["upn"])
    hosts,serials=defaultdict(set),defaultdict(set)
    for a in laptops.values():
        if a["upn"]:
            directory[a["upn"].casefold()].add(a["upn"])
        hosts[host(a["hostname"])].add(a["id"])
        if serial(a["serial"]):
            serials[serial(a["serial"])].add(a["id"])
    other_devices=db.execute("SELECT hostname,serial FROM laptop WHERE country<>?",(scope,))
    other_hosts,other_serials=set(),set()
    for device in other_devices:
        other_hosts.add(host(device["hostname"]))
        if serial(device["serial"]):
            other_serials.add(serial(device["serial"]))
    parsed=[]
    for r in rows:
        country=val(r,"Country","Cntr","Country code").upper()
        if country and {"GREECE":"GR","BULGARIA":"BG"}.get(country,country)!=scope:
            continue
        h=host(val(r,"Name","Device name","Hostname","ComputerName","DNSHostName","DisplayName","PCnr","PC-NAME"))
        s=serial(val(r,"Serial number","Serial","BIOS serial number"))
        if not country and not (hosts.get(h) or serials.get(s)) and (h in other_hosts or s in other_serials):
            continue
        if h or s:
            parsed.append((h,s,val(r,"Assigned to","Primary user UPN","Primary user email address","User principal name","UPN","Primary user display name"),r))
    if not parsed:
        raise ValueError("No matching device columns. Include hostname or serial number.")
    hn=Counter(h for h,s,u,r in parsed if h)
    sn=Counter(s for h,s,u,r in parsed if s)
    seen=set()
    out=[]
    for h,s,user,r in parsed:
        hits=hosts[h]|serials[s]
        seen.update(hits)
        matched=[laptops[i] for i in sorted(hits)]
        issue=[]
        if hn[h]>1 or sn[s]>1:
            issue.append("Duplicate in export")
        if not hits:
            issue.append("Only in export")
        elif len(hits)>1:
            issue.append("Identity conflict")
        else:
            a=matched[0]
            if a["status"]=="RETIRED":
                issue.append("Decommissioned in export")
            if s and serial(a["serial"]) and s!=serial(a["serial"]):
                issue.append("Serial differs")
            if h and h!=host(a["hostname"]):
                issue.append("Hostname differs")
            if source=="Repair tickets" and a["status"]!="IN_SERVICE":
                issue.append("Open repair ticket outside IN_SERVICE")
            if source in ("Intune","ServiceNow") and (a["upn"] or user):
                if not user or not a["upn"] or directory[user.casefold()]!={a["upn"]}:
                    issue.append("Check assignee")
            if source=="AD computers" and directory_left(val(r,"Enabled"),""):
                issue.append("Disabled computer")
        field_map={"Duplicate in export":"hostname serial","Only in export":"hostname serial","Identity conflict":"hostname serial",
                   "Decommissioned in export":"hostname status","Serial differs":"serial","Hostname differs":"hostname",
                   "Check assignee":"assignee","Disabled computer":"hostname status","Open repair ticket outside IN_SERVICE":"status location"}
        findings=[finding("comparison","error" if msg=="Identity conflict" else "warning",field_map[msg],source+": "+msg) for msg in issue]
        out.append({"ids":sorted(hits),"findings":findings,"finding":" · ".join(issue) or "Matched","hostname":h,"serial":s,"user":user,
                    "inventory":", ".join(a["hostname"] for a in matched),"assignee":", ".join(a["upn"] for a in matched if a["upn"])})
    for a in laptops.values():
        if a["id"] in seen or a["status"] in ("RECEIVED","RETIRED"):
            continue
        if source=="Repair tickets" and a["status"]!="IN_SERVICE":
            continue
        msg="IN_SERVICE without a matching repair ticket" if source=="Repair tickets" else "Only in inventory"
        out.append({"finding":msg,"ids":[a["id"]],"findings":[finding("comparison","warning","hostname status",source+": "+msg)],
                    "inventory":a["hostname"],"assignee":a["upn"]})
    return out
