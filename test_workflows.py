"""Exercise the same HTTP and JSON command paths used by operators, using disposable databases."""
import csv
import io
import json
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime,timedelta,timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request,urlopen
from openpyxl import load_workbook
from app import Handler
from commands import execute
from inventory import connect
from validation import cpu_class

def cmd(name,**data):
    return {"type":name,"data":data}


class Workflows(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"test.sqlite3"
        with closing(connect(self.path)) as db:
            execute(db,[cmd("workspace.initialize")],"System",bootstrap=True)
        self.server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        self.server.database=self.path
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base=f"http://127.0.0.1:{self.server.server_port}"

    def request(self,path,payload=None,headers=None,country="GR"):
        path+=("&" if "?" in path else "?")+"country="+country
        data=payload if isinstance(payload,bytes) else json.dumps(payload).encode() if payload is not None else None
        req=Request(self.base+path,data=data,headers={"X-LaptopList":"1",**(headers or {})})
        with urlopen(req,timeout=10) as res:
            return json.load(res) if res.headers.get_content_type()=="application/json" else res.read()

    def run_cmd(self,name,**data):
        return self.request("/api/commands",cmd(name,**data))["results"][0]

    def confirmed(self,name,country="GR",**data):
        check=self.reject(409,self.request,"/api/commands",cmd(name,**data),country=country)["verification"]
        self.assertIn("acknowledge",check)
        return self.request("/api/commands",cmd(name,**data,acknowledge=check["acknowledge"]),country=country)["results"][0]

    def person(self,first="Alex"):
        return self.run_cmd("person.create",first=first,last="Example",upn=f"fixture-{first.lower()}@gr.example",
                            city="Athens",emails=[f"fixture-{first.lower()}@mail.example"])["id"]

    def reject(self,http_status,func,*args,**kwargs):
        with self.assertRaises(HTTPError) as err:
            func(*args,**kwargs)
        self.assertEqual(err.exception.code,http_status)
        return json.load(err.exception)

    def test_contact_phone_on_employee_and_exchange(self):
        csv_ad=b"UserPrincipalName,GivenName,Surname,Enabled\nfixture-example@gr.example,Alex,Example,True\n"
        preview=self.request("/api/preview?mode=employees&name=roster.csv",csv_ad)
        self.run_cmd("import.apply",token=preview["token"])
        person=self.request("/api/overview")["people"][0]
        self.assertIn("phone",person["profile_fields"])
        self.assertEqual(person["phone"],"")
        phone="+30 000 000 0000"
        self.run_cmd("person.update",target=person["upn"],revision=person["revision"],phone=phone)
        self.run_cmd("comment.add",kind="person",target=person["id"],revision=person["revision"]+1,field="phone",text="Dated contact list")
        updated=self.request("/api/overview")["people"][0]
        self.assertIn("phone",updated["pins"])
        backup=self.request("/api/backup")
        for name,path in (("people.csv","/api/people.csv"),("people.xlsx","/api/workbook.xlsx")):
            plan=self.request("/api/preview?mode=people&name="+name,self.request(path))
            self.assertEqual(plan["counts"],{"Unchanged":1})
        sheet=load_workbook(io.BytesIO(self.request("/api/workbook.xlsx")),read_only=True)["People"]
        headers,values=list(sheet.values)
        self.assertEqual(values[headers.index("Contact phone")],phone)
        self.run_cmd("person.update",target=person["upn"],revision=updated["revision"],phone="")
        self.assertNotIn("phone",self.request("/api/overview")["people"][0]["pins"])
        plan=self.request("/api/preview?mode=restore&name=test.sqlite3",backup)
        self.run_cmd("import.apply",token=plan["token"])
        self.assertEqual(self.request("/api/overview")["people"][0]["phone"],phone)

    def test_add_contact_phone_to_existing_database(self):
        from exchange import BACKUP_LINKS,backup_rows
        from inventory import SCHEMA_V2
        path=self.path.with_name("previous.sqlite3")
        with closing(connect(path)) as db:
            db.executescript(SCHEMA_V2)
            with db:
                db.execute("INSERT INTO workspace VALUES(1,'old-test-workspace')")
                db.execute("INSERT INTO planning(country) VALUES('GR')")
                db.execute("INSERT INTO person(first,last,upn,employment,state) VALUES('Alex','Example','fixture-alex@gr.example','Employee','Active')")
                db.execute(BACKUP_LINKS)
            self.assertEqual(backup_rows(path.read_bytes(),"GR")["person"][0][-1],"")
            db.execute("DROP TABLE backup_assignment")
            for _ in range(2):
                execute(db,[cmd("workspace.initialize")],"System",bootstrap=True)
            data=db.execute("SELECT upn,revision,phone FROM person").fetchone()
            self.assertEqual(tuple(data),("fixture-alex@gr.example",1,""))

    def test_assignment_lifecycle_and_field_comment(self):
        alex=self.person()
        bob=self.person("Boris")
        a=self.confirmed("laptop.create",hostname="ONE",status="AT_USER",assignee=alex,note="Signed receipt")["id"]
        self.run_cmd("laptop.create",hostname="TWO")
        extra=dict(target="TWO",revision=1,status="AT_USER",assignee=alex)
        verification=self.reject(409,self.run_cmd,"laptop.update",**extra)["verification"]
        self.assertEqual(verification["also_holds"],["ONE"])
        self.confirmed("laptop.update",**extra,also_holds=["ONE"])
        self.run_cmd("comment.add",kind="laptop",target=a,revision=1,field="assignee",text="Handover signed")
        self.run_cmd("laptop.update",target=a,revision=1,ram="32 GB")
        self.assertIn("assignee",self.request("/api/overview")["laptops"][0]["pins"])
        self.confirmed("laptop.update",target=a,revision=2,assignee=bob)
        self.confirmed("laptop.update",target=a,revision=3,assignee=alex,also_holds=["TWO"])
        self.assertNotIn("assignee",self.request("/api/overview")["laptops"][0]["pins"])
        history=self.request(f"/api/history?kind=laptop&id={a}")
        self.assertIn("Handover signed",[r["message"] for r in history["rows"]])
        self.assertTrue(any("Released ONE" in r["message"] for r in self.request(f"/api/history?kind=person&id={bob}")["rows"]))
        self.confirmed("person.update",target=alex,revision=1,state="Left")
        self.assertIn("Return due",self.request("/api/overview")["people"][0]["flags"])
        self.confirmed("laptop.update",target=a,revision=4,status="FREE")
        self.reject(400,self.run_cmd,"laptop.update",target=a,revision=5,status="RETIRED")
        self.run_cmd("laptop.update",target=a,revision=5,status="RETIRED",note="Mainboard failure")
        self.reject(400,self.run_cmd,"laptop.update",target=a,revision=6,status="AT_USER",assignee=alex)

    def test_atomic_batches_log_paging_and_stale_edits(self):
        batch=b'{"type":"laptop.create","data":{"hostname":"A"}}\n{"type":"laptop.create","data":{"hostname":"A"}}'
        self.reject(400,self.request,"/api/commands",batch)
        self.assertEqual([],self.request("/api/overview")["laptops"])
        self.assertEqual(["Rejected","Rolled back"],[r["outcome"] for r in self.request("/api/log")["rows"][:2]])
        ident=self.run_cmd("laptop.create",hostname="PC0")["id"]
        paths=("/api/log?",f"/api/history?kind=laptop&id={ident}&")
        baseline={path:self.request(path)["total"] for path in paths}
        self.request("/api/commands",[
            cmd("comment.add",kind="laptop",target=ident,revision=1,text=f"Note {i}")
            for i in range(403)
        ])
        self.assertEqual(400,self.request("/api/overview")["page_size"])
        for path,initial in baseline.items():
            first=self.request(path+"page=1")
            second=self.request(path+"page=2")
            self.assertEqual((first["size"],first["total"],len(first["rows"])),(400,initial+403,400))
            self.assertEqual((second["page"],len(second["rows"])),(2,initial+3))
            self.assertTrue({row["id"] for row in first["rows"]}.isdisjoint(row["id"] for row in second["rows"]))
        self.reject(409,self.run_cmd,"laptop.update",target="PC0",revision=9,ram="8")
        self.assertIn("also_holds",self.request("/api/log")["prompt"])

    def test_cpu_class_labels(self):
        for raw,short in (
            ("AMD Ryzen™ 7 250","R7"),
            ("AMD R7 5700U","R7"),
            ("R3 4300U","R3"),
            ("Ryzen® AI 5 330","R5 AI"),
            ("Intel Core™ i7-1370P","i7"),
            ("Intel Core Ultra 7 265U","Ultra 7"),
            ("Intel Core 5 120U","Core 5"),
            ("Apple M4 Pro","M4"),
            ("Apple A18 Pro","Apple A18 Pro"),
            ("",""),
        ):
            with self.subTest(cpu=raw):
                self.assertEqual(cpu_class(raw),short)

    def test_legacy_retirement_is_audited_once_and_imported_as_retired(self):
        ident=self.run_cmd("laptop.create",hostname="OLD")["id"]
        with closing(connect(self.path)) as db:
            with db:
                db.execute("UPDATE laptop SET status='DISPOSAL' WHERE id=?",(ident,))
            for _ in range(2):
                execute(db,[cmd("workspace.initialize")],"System",bootstrap=True)
        data=self.request("/api/overview")
        self.assertNotIn("DISPOSAL",data["states"])
        self.assertEqual((data["laptops"][0]["status"],data["laptops"][0]["revision"]),("RETIRED",2))
        messages=[r["message"] for r in self.request(f"/api/history?kind=laptop&id={ident}")["rows"]]
        self.assertEqual(messages.count("Status: DISPOSAL → RETIRED"),1)
        raw=b"Hostname,Status,Lifecycle note\nOTHER,DISPOSED,End of life\n"
        p=self.request("/api/preview?mode=inventory&name=stock.csv",raw)
        self.assertEqual(p["changes"][0]["data"]["status"],"RETIRED")
        self.run_cmd("import.apply",token=p["token"])
        self.assertTrue(all(r["status"]=="RETIRED" for r in self.request("/api/overview")["laptops"]))

    def test_recent_hardware_defaults_and_expiry(self):
        self.run_cmd("laptop.create",hostname="A",serial="ABC",cpu="Example CPU",ram="16 GB")
        self.run_cmd("laptop.update",target="A",revision=1,ram="64 GB")
        self.run_cmd("laptop.create",hostname="B")
        a,b=self.request("/api/overview")["laptops"]
        self.assertEqual(("16 GB","",a["cpu"]),(b["ram"],b["serial"],b["cpu"]))
        with closing(connect(self.path)) as db,db:
            db.execute("UPDATE command_log SET time=?",((datetime.now(timezone.utc)-timedelta(days=6)).isoformat(),))
        self.assertFalse(self.request("/api/overview")["defaults"])

    def test_employee_import_scope_manual_identity_and_transient_comparison(self):
        self.person()
        header="UserPrincipalName,GivenName,Surname,City,Mail,Enabled,OU\n"
        records=header+"fixture-zoe@gr.example,Zoe,Example,Athens,fixture-zoe@mail.example,True,Synced\n"+"fixture-ivan@bg.example,Ivan,Example,Sofia,fixture-ivan@mail.example,False,Leavers\n"
        def sync(raw,scope,complete):
            p=self.request("/api/preview?mode=employees&name=roster.csv&scope="+scope+"&complete="+complete,raw.encode())
            self.run_cmd("import.apply",token=p["token"])
        sync(records,"GR","0")
        bg=self.request("/api/preview?mode=employees&name=roster.csv",records.encode(),country="BG")
        self.request("/api/commands",cmd("import.apply",token=bg["token"]),country="BG")
        people={p["upn"]:p for p in self.request("/api/overview")["people"]}
        self.assertEqual("Zoe. Example",people["fixture-zoe@gr.example"]["name"])
        self.assertIn("Needs laptop",people["fixture-zoe@gr.example"]["flags"])
        self.assertNotIn("fixture-ivan@bg.example",people)
        self.assertEqual("Left",self.request("/api/overview",country="BG")["people"][0]["state"])
        self.reject(400,self.run_cmd,"person.update",target="fixture-zoe@gr.example",revision=1,state="Left")
        sync(header+"fixture-beth@gr.example,Beth,Example,Thessaloniki,fixture-beth@mail.example,True,Synced\n","GR","0")
        sync(header+"fixture-beth@gr.example,Beth,Example,Thessaloniki,fixture-beth@mail.example,True,Synced\n","GR","1")
        people={p["upn"]:p for p in self.request("/api/overview")["people"]}
        self.assertEqual("Left",people["fixture-zoe@gr.example"]["state"])
        self.assertEqual("Active",people["fixture-alex@gr.example"]["state"])
        before=self.request("/api/log")["total"]
        comp=self.request("/api/compare?source=ServiceNow&scope=GR&name=devices.csv",b"Name,Serial number,Assigned to\nTEST,ABC,X\n")
        self.assertEqual("Only in export",comp[0]["finding"])
        self.assertEqual(before,self.request("/api/log")["total"])
        for change in ({"city":"Sofia"},{"emails":["wrong@example.org"]},{"upn":"wrong@other.gr.example"}):
            self.reject(400,self.run_cmd,"person.update",target="fixture-alex@gr.example",revision=1,**change)

    def test_bulk_verification_is_explicit_atomic_and_current(self):
        pid=self.person()
        self.confirmed("laptop.create",hostname="ONE",status="AT_USER",assignee=pid)
        raw=b"Hostname,Status,Assignee\nTWO,AT_USER,fixture-alex@gr.example\nTHREE,AT_USER,fixture-alex@gr.example\n"
        url="/api/preview?mode=inventory&name=laptops.csv"
        preview=self.request(url,raw)
        self.assertEqual(len([v for v in preview["checks"] if "also_holds" in v]),2)
        self.reject(409,self.run_cmd,"import.apply",token=preview["token"],verified=preview["checks"][:1])
        self.assertEqual(len(self.request("/api/overview")["laptops"]),1)
        self.run_cmd("laptop.update",target="ONE",revision=1,ram="8 GB")
        self.reject(409,self.run_cmd,"import.apply",token=preview["token"],verified=preview["checks"])
        fresh=self.request(url,raw)
        self.run_cmd("import.apply",token=fresh["token"],verified=fresh["checks"])
        self.assertEqual(len(self.request("/api/overview")["people"][0]["laptops"]),3)

    def test_country_boundaries_include_commands_exports_previews_and_restore(self):
        greek=self.run_cmd("laptop.create",hostname="GREEK",ram="16 GB")
        def bg(path,payload=None):
            return self.request(path,payload,country="BG")
        bulgarian=bg("/api/commands",cmd("laptop.create",hostname="BULGARIAN"))["results"][0]
        self.assertEqual(bg("/api/overview")["laptops"][0]["ram"],"")
        self.reject(400,bg,"/api/commands",cmd("laptop.update",target=greek["id"],revision=1,ram="8 GB"))
        self.reject(400,bg,"/api/history?kind=laptop&id="+str(greek["id"]))
        self.reject(400,bg,"/api/commands",cmd("laptop.create",hostname="WRONG",country="GR"))
        self.reject(400,self.request,"/api/overview",country="All")
        self.assertNotIn(b"BULGARIAN",self.request("/api/inventory.csv"))
        self.assertNotIn("BULGARIAN",json.dumps(self.request("/api/log")))
        preview=self.request("/api/preview?mode=inventory&name=items.csv",b"Hostname,Country\nA,GR\nB,BG\n")
        self.assertEqual([c["data"]["hostname"] for c in preview["changes"]],["A"])
        self.reject(400,bg,"/api/commands",cmd("import.apply",token=preview["token"]))
        gr_backup=self.request("/api/backup")
        self.reject(400,bg,"/api/preview?mode=restore&name=test.sqlite3",gr_backup)
        self.run_cmd("laptop.update",target="GREEK",revision=1,ram="64 GB")
        restore=self.request("/api/preview?mode=restore&name=test.sqlite3",gr_backup)
        self.run_cmd("import.apply",token=restore["token"])
        self.assertEqual(self.request("/api/overview")["laptops"][0]["ram"],"16 GB")
        self.assertEqual(bg("/api/overview")["laptops"][0]["id"],bulgarian["id"])

    def test_cross_country_holder_survives_either_country_restore(self):
        greek=self.person()
        def bg(path,payload=None):
            return self.request(path,payload,country="BG")
        self.confirmed("laptop.create",country="BG",hostname="BG-01",status="AT_USER",assignee="fixture-alex@gr.example")
        self.assertFalse(bg("/api/overview")["people"])
        self.assertEqual(bg("/api/overview")["laptops"][0]["upn"],"fixture-alex@gr.example")
        self.assertEqual(self.request("/api/overview")["people"][0]["outside_assignments"],1)
        for country in ("BG","GR"):
            backup=self.request("/api/backup",country=country)
            r=self.request("/api/preview?mode=restore&name=test.sqlite3",backup,country=country)
            self.request("/api/commands",cmd("import.apply",token=r["token"]),country=country)
            self.assertEqual(bg("/api/overview")["laptops"][0]["assignee"],greek)
        self.confirmed("laptop.update",country="BG",target="BG-01",status="FREE",revision=1)
        self.assertEqual(self.request("/api/overview")["people"][0]["outside_assignments"],0)

    def test_fleet_age_and_planning_inputs(self):
        from datetime import date
        year=date.today().year
        entries=[]
        def devices(n,offset,status="IN_SERVICE",issues=""):
            for _ in range(n):
                entries.append(cmd("laptop.create",hostname=f"BI{len(entries)}",year=str(year-offset),
                                   status=status,issues=issues))
        devices(3,3,"FREE","No Issues")
        devices(1,4,"FREE","No Issues")
        devices(1,1,"FREE","")
        devices(5,5)
        devices(4,6)
        devices(2,9)
        devices(2,7,"SPECIAL_USE")
        entries.append(cmd("laptop.create",hostname="NO-YEAR",year="",status="IN_SERVICE"))
        self.request("/api/commands",entries)
        report=self.request("/api/bi")
        self.assertEqual((3,4,17),(report["fresh"],report["totals"]["clear"],report["totals"]["total"]))
        self.assertEqual("Unknown",report["rows"][-1]["year"])
        self.assertEqual([(6,3,330000),(11,8,880000)],
                         [(s["replace"],s["buy"],s["cost_cents"]) for s in report["scenarios"]])
        override=self.request("/api/bi?unit_cost=1000.50&extra_employees=2")
        self.assertEqual(500250,override["scenarios"][0]["cost_cents"])
        self.assertEqual(110000,self.request("/api/bi")["unit_cents"])
        self.run_cmd("bi.update",unit_cost="1000.50",extra_employees=2,revision=1)
        self.assertEqual(100050,self.request("/api/bi")["unit_cents"])
        self.assertEqual(110000,self.request("/api/bi",country="BG")["unit_cents"])
        self.reject(409,self.run_cmd,"bi.update",unit_cost="100",extra_employees=0,revision=1)
        self.reject(400,self.run_cmd,"bi.update",unit_cost="-5",extra_employees=0,revision=2)
        self.reject(400,self.run_cmd,"bi.update",unit_cost="5",extra_employees=0.5,revision=2)

    def test_global_serial_identity_existing_errors_and_safe_corrections(self):
        a=self.run_cmd("laptop.create",hostname="DEMO-GR-1",serial=" XZ-123 ",cpu="Intel i7-1370P",ram="16",disk="512")
        self.reject(400,self.request,"/api/commands",cmd("laptop.create",hostname="DEMO-BG-2",serial="xz-123"),country="BG")
        for value in ("N/A","0","To be filled by O.E.M."):
            self.reject(400,self.run_cmd,"laptop.create",hostname="UNKNOWN",serial=value)
        self.reject(400,self.run_cmd,"laptop.create",hostname="NEG",ram="-16 GB")
        self.run_cmd("laptop.create",hostname="OLD")
        with closing(connect(self.path)) as db,db:
            db.execute("UPDATE laptop SET serial='xz-123',status='AT_USER' WHERE hostname='OLD'")
        devices={r["hostname"]:r for r in self.request("/api/overview")["laptops"]}
        old=devices["OLD"]
        fields={f["code"]:f["fields"] for f in old["findings"] if f["level"]=="error"}
        self.assertEqual(set(fields["no_holder"]),{"status","assignee"})
        self.assertEqual(set(fields["serial_duplicate"]),{"hostname","serial"})
        self.assertEqual((devices["DEMO-GR-1"]["cpu_class"],devices["DEMO-GR-1"]["disk_label"]),("i7","512 GB"))
        self.run_cmd("laptop.update",target=old["id"],revision=old["revision"],ram="32 GB")
        self.confirmed("laptop.update",target="OLD",revision=2,serial="XZ-222",status="FREE")
        self.assertFalse(any(f["level"]=="error" for d in self.request("/api/overview")["laptops"] for f in d["findings"]))
        self.reject(400,self.request,"/api/preview?mode=inventory&name=stock.csv",b"Hostname,Serial number\nNEW,XZ-123\n")
        self.reject(400,self.request,"/api/preview?mode=inventory&name=stock.csv",b"Hostname,Serial number\nC,SERIAL9\nD,serial9\n")

    def test_repair_reconciliation_and_legacy_purpose(self):
        self.run_cmd("laptop.create",hostname="REP",status="IN_SERVICE")
        self.run_cmd("laptop.create",hostname="LAB",status="SPECIAL_USE")
        overview=self.request("/api/overview")
        devices={d["hostname"]:d for d in overview["laptops"]}
        self.assertIn("purpose",[f["code"] for f in devices["LAB"]["findings"]])
        self.run_cmd("comment.add",kind="laptop",target="LAB",revision=1,field="status",text="Meeting room terminal")
        self.assertNotIn("purpose",[f["code"] for f in self.request("/api/overview")["laptops"][0]["findings"]])
        result=self.request("/api/compare?source=Repair%20tickets&name=repairs.csv",b"PCnr,friendlyID\nLAB,RN123\n")
        self.assertEqual({r["finding"] for r in result},{"Open repair ticket outside IN_SERVICE","IN_SERVICE without a matching repair ticket"})
        self.assertTrue(all(r["ids"] and r["findings"] for r in result))

    def test_mass_departure_confirmation_and_partial_scope(self):
        header="UserPrincipalName,GivenName,Surname,Enabled\n"
        rows=[f"fixture-p{i}@gr.example,User{i},Person{i},true\n" for i in range(5)]
        url="/api/preview?mode=employees&name=ad.csv"
        initial=self.request(url,(header+"".join(rows)).encode())
        self.run_cmd("import.apply",token=initial["token"],verified=initial["checks"])
        partial=self.request(url,(header+rows[0]).encode())
        self.assertFalse(partial["changes"])
        full=self.request(url+"&complete=1",(header+rows[0]).encode())
        self.assertIn("4 departures",full["checks"][0]["messages"][0])
        self.reject(409,self.run_cmd,"import.apply",token=full["token"])
        self.assertTrue(all(p["state"]=="Active" for p in self.request("/api/overview")["people"]))
        self.run_cmd("import.apply",token=full["token"],verified=full["checks"])
        self.assertEqual(sum(p["state"]=="Left" for p in self.request("/api/overview")["people"]),4)

    def test_hardware_highlights_are_not_findings_or_confirmations(self):
        from datetime import date
        year=date.today().year
        samples=[
            (0,"32 GB",None,"ram-high"), (3,"16 GB",None,None),
            (4,"12","age-4","ram-moderate"), (5,"11.9","age-5","ram-low"),
            (6,"15.5 GB","age-6","ram-moderate"), (9,"32768 MiB","age-6","ram-high"),
            (1,"31.9",None,None), (1,"1 TB",None,"ram-high"),
        ]
        for i,(age,ram,_,_) in enumerate(samples):
            self.run_cmd("laptop.create",hostname=f"TEST-{i}",model="Example",year=str(year-age),ram=ram,cpu="i7",disk="512",serial=f"S-{i}")
        self.run_cmd("laptop.create",hostname="UNKNOWN",year="",ram="")
        data={r["hostname"]:r for r in self.request("/api/overview")["laptops"]}
        for i,(_,_,age_band,ram_band) in enumerate(samples):
            record=data[f"TEST-{i}"]
            self.assertEqual({k:v["band"] for k,v in record["highlights"].items()},
                             {k:v for k,v in (("year",age_band),("ram",ram_band)) if v})
            self.assertEqual(record["findings"],[])
        self.assertEqual(data["TEST-3"]["ram_label"],"11.9 GB")
        self.assertEqual(data["UNKNOWN"]["highlights"],{})
        self.assertFalse(any(set(f["fields"]) & {"ram","year"} for f in data["UNKNOWN"]["findings"]))
        self.run_cmd("laptop.update",target="UNKNOWN",revision=1,year=str(year+1),ram="not recorded")
        unknown=next(r for r in self.request("/api/overview")["laptops"] if r["hostname"]=="UNKNOWN")
        self.assertEqual(unknown["highlights"],{})
        self.assertFalse(any(set(f["fields"]) & {"ram","year"} for f in unknown["findings"]))

    def test_file_roundtrip_restore_and_gateway(self):
        self.person()
        self.run_cmd("laptop.create",hostname="A",issues="=literal")
        backup=self.request("/api/backup")
        csvdata=self.request("/api/inventory.csv")
        p=self.request("/api/preview?mode=inventory&name=roundtrip.csv",csvdata)
        self.assertEqual(p["counts"],{"Unchanged":1})
        book=self.request("/api/workbook.xlsx")
        self.assertEqual(load_workbook(io.BytesIO(book),read_only=True).sheetnames,["Inventory","People","History","Commands"])
        rows=list(csv.reader(io.StringIO(csvdata.decode("utf-8-sig"))))
        rows[1][rows[0].index("Hostname")]="B"
        buf=io.StringIO();csv.writer(buf).writerows(rows)
        plan=self.request("/api/preview?mode=inventory&name=roundtrip.csv",buf.getvalue().encode())
        self.run_cmd("import.apply",token=plan["token"],verified=plan["checks"])
        self.assertEqual([x["hostname"] for x in self.request("/api/overview")["laptops"]],["B"])
        r=self.request("/api/preview?mode=restore&name=test.sqlite3",backup)
        self.run_cmd("import.apply",token=r["token"])
        self.assertEqual([x["hostname"] for x in self.request("/api/overview")["laptops"]],["A"])
        self.assertTrue(list((self.path.parent/"restore-points").iterdir()))
        self.server.gateway_origin="https://team.invalid"
        self.server.gateway_key=b"test-only"
        team={"X-LaptopList-Gateway":"test-only","X-LaptopList-Actor":"Pilot"}
        self.reject(403,self.request,"/api/overview")
        self.assertFalse(self.request("/api/overview",headers=team)["can_restore"])
        self.reject(403,self.request,"/api/preview?mode=restore&name=r.sqlite3",backup,team)
        self.reject(403,self.request,"/api/commands",cmd("laptop.create",hostname="X"),{**team,"Origin":"https://other.invalid"})
        self.request("/api/commands",cmd("laptop.create",hostname="X",cpu="New"),team)
        self.assertEqual("New",self.request("/api/overview",headers=team)["defaults"]["cpu"])
        self.assertFalse(self.request("/api/overview",headers={**team,"X-LaptopList-Actor":"Other"})["defaults"])

if __name__=="__main__":
    unittest.main()
