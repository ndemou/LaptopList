"""Portable spreadsheets, SQLite backup and checked administrative restore."""
import csv
import io
import sqlite3
import tempfile
import uuid
from contextlib import closing
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from commands import normalize_retirements
from inventory import LABEL, LAPTOP, PERSON, SCHEMA, SCHEMA_V2, TABLES, connect, overview

def export_tables(db):
    data=overview(db,"")
    workspace=db.execute("SELECT uid FROM workspace").fetchone()[0]
    def table(records,keys):
        headers=["Workspace ID","Record ID","Revision",*[LABEL[k] for k in keys]]
        values=[]
        for r in records:
            row=[workspace,r["id"],r["revision"]]
            for k in keys:
                v=r["upn"] if k=="assignee" else r[k]
                row.append("; ".join(v) if isinstance(v,list) else v)
            values.append(row)
        return headers,values
    return {"Inventory":table(data["laptops"],LAPTOP),"People":table(data["people"],PERSON)}


def csv_bytes(headers,rows):
    buf=io.StringIO(newline="")
    writer=csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(["'"+v if isinstance(v,str) and v.startswith(("=","+","-","@","'","\r","\n","\t")) else v for v in row])
    return buf.getvalue().encode("utf-8-sig")


def workbook(db):
    tables=export_tables(db)
    for name,query in (("History","""SELECT h.time,h.actor,l.hostname,p.upn,h.field,h.message,h.pinned
        FROM local_history h LEFT JOIN local_laptop l ON l.id=h.laptop_id LEFT JOIN local_person p ON p.id=h.person_id ORDER BY h.id"""),
                       ("Commands","SELECT time,actor,command,outcome,result FROM local_command_log ORDER BY id")):
        result=db.execute(query)
        tables[name]=([col[0] for col in result.description],result.fetchall())
    book=Workbook()
    book.remove(book.active)
    for name,(headers,values) in tables.items():
        sheet=book.create_sheet(name)
        sheet.append(headers)
        for cell in sheet[1]:
            cell.font=Font(color="FFFFFF",bold=True)
            cell.fill=PatternFill("solid",fgColor="213953")
        for index,value in enumerate(values,2):
            for col,v in enumerate(value,1):
                cell=sheet.cell(index,col,v)
                if isinstance(v,str):
                    cell.data_type="s"
        for i,col in enumerate(headers,1):
            sheet.column_dimensions[get_column_letter(i)].width=max(16,min(50,len(col)+12))
        sheet.freeze_panes="A2"
        sheet.auto_filter.ref=sheet.dimensions
    out=io.BytesIO()
    book.save(out)
    return out.getvalue()


BACKUP_LINKS="CREATE TABLE backup_assignment(laptop_id INTEGER PRIMARY KEY REFERENCES laptop, holder_upn TEXT NOT NULL)"


def backup(db,target):
    with closing(sqlite3.connect(target)) as dst, dst:
        dst.executescript(SCHEMA)
        dst.execute(BACKUP_LINKS)
        refs=dict(db.execute("""SELECT l.id,p.upn FROM local_laptop l JOIN person p ON p.id=l.assignee
            WHERE p.id NOT IN (SELECT id FROM local_person)"""))
        for table in TABLES:
            source="workspace" if table=="workspace" else "local_"+table
            rows=db.execute(f"SELECT * FROM {source}")
            args=",".join("?" for _ in rows.description)
            for row in rows:
                values=dict(row)
                if table=="laptop" and row["id"] in refs:
                    values["assignee"]=None
                dst.execute(f"INSERT INTO {table} VALUES({args})",tuple(values.values()))
        dst.executemany("INSERT INTO backup_assignment VALUES(?,?)",refs.items())


def backup_rows(raw,country):
    if not raw.startswith(b"SQLite format 3\0"):
        raise ValueError("Choose a LaptopList SQLite backup.")
    with tempfile.TemporaryDirectory() as folder:
        path=Path(folder)/"check.sqlite3"
        path.write_bytes(raw)
        with closing(connect(path,country)) as src,closing(sqlite3.connect(":memory:")) as reference:
            src.execute("PRAGMA query_only=ON")
            version=src.execute("PRAGMA user_version").fetchone()[0]
            if version not in (2,3):
                raise ValueError("This backup uses another schema.")
            reference.executescript(SCHEMA_V2 if version==2 else SCHEMA)
            reference.execute(BACKUP_LINKS)
            schema="SELECT name,type,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
            if [tuple(r) for r in src.execute(schema)]!=reference.execute(schema).fetchall():
                raise ValueError("This backup uses another schema.")
            if src.execute("PRAGMA quick_check").fetchone()[0]!="ok" or src.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Backup integrity check failed.")
            if src.execute("SELECT count(*) FROM local_planning").fetchone()[0]!=1:
                raise ValueError("Choose a backup for the selected country.")
            for table in TABLES[1:]:
                if src.execute(f"SELECT (SELECT count(*) FROM {table})-(SELECT count(*) FROM local_{table})").fetchone()[0]:
                    raise ValueError("The backup contains records outside the selected country.")
            result={t:[tuple(r) for r in src.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in (*TABLES,"backup_assignment")}
            if version==2:
                result["person"]=[(*row,"") for row in result["person"]]
            return result


def blocking_findings(db):
    data=overview(db,"")
    return {(r["hostname"] if kind=="laptops" else r["upn"], f["code"], f["message"])
            for kind in ("laptops","people") for r in data[kind] for f in r["findings"] if f["level"]=="error"}


def restore(db,rows,path,actor):
    prior=blocking_findings(db)
    folder=path.parent/"restore-points"
    folder.mkdir(exist_ok=True)
    target=folder/f"LaptopList-{uuid.uuid4().hex}.sqlite3"
    with closing(connect(path,db.country)) as original:
        original.execute("BEGIN")
        backup(original,target)
    outside=list(db.execute("""SELECT l.id,p.upn FROM laptop l JOIN local_person p ON p.id=l.assignee
        WHERE l.country<>?""",(db.country,)))
    returning={row[3] for row in rows["person"]}
    if any(r["upn"] not in returning for r in outside):
        raise ValueError("This restore would remove a person who holds a laptop in another country.")
    db.execute("PRAGMA defer_foreign_keys=ON")
    for t in ("history","laptop","person"):
        db.execute(f"DELETE FROM {t} WHERE id IN (SELECT id FROM local_{t})")
    db.execute("DELETE FROM planning WHERE country=?",(db.country,))
    for t,values in rows.items():
        if t in ("workspace","backup_assignment") or not values:
            continue
        if t=="command_log":
            db.executemany("INSERT OR IGNORE INTO command_log(uid,time,actor,command,outcome,result,country) VALUES(?,?,?,?,?,?,?)",
                           (row[1:] for row in values))
        else:
            db.executemany(f"INSERT INTO {t} VALUES({','.join('?' for _ in values[0])})",values)
    for lid,upn in [*outside,*rows["backup_assignment"]]:
        holder=db.execute("SELECT id FROM person WHERE upn=?",(upn,)).fetchone()
        if not holder:
            raise ValueError(f"Restore the holder {upn} in their home country first.")
        db.execute("UPDATE laptop SET assignee=? WHERE id=?",(holder[0],lid))
    normalize_retirements(db,actor,restored_country_only=True)
    introduced=blocking_findings(db)-prior
    if introduced:
        target_name,_,problem=sorted(introduced)[0]
        raise ValueError(f"Restore introduces an invalid record: {target_name}: {problem}")
    return {"restored":{t:len(v) for t,v in rows.items()},"restore_point":target.name}
