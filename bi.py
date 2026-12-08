"""Country inventory age bands and replacement planning, following the workbook's OVERVIEW sheet."""
import re
from datetime import date
from decimal import Decimal
from functools import lru_cache

STATUSES = ("AT_USER", "IN_SERVICE", "FREE")


def inputs(unit_cost, extra_employees):
    price, hires = str(unit_cost).strip(), str(extra_employees).strip()
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?",price):
        raise ValueError("Enter a nonnegative euro price with up to two decimal places.")
    if not re.fullmatch(r"[0-9]{1,6}",hires):
        raise ValueError("Expected employees must be a nonnegative whole number (up to six digits).")
    return int(Decimal(price)*100),int(hires)


def age_table(records,year):
    bands=[]
    for offset in range(7):
        age=("0 yr","<1 yr")[offset] if offset<2 else f"~{offset-1} yr"
        bands.append({"year":str(year-offset),"age":age})
    bands.extend(({"year":f"Before {year-6}","age":"Older"},{"year":"Unknown","age":"—"}))
    for band in bands:
        band.update(dict.fromkeys((*STATUSES,"total","clear"),0))
    for r in records:
        status=r["status"]
        if status not in STATUSES:
            continue
        model_year=str(r["year"]).strip()
        if re.fullmatch(r"[1-9][0-9]{3}",model_year) and int(model_year)<=year:
            i=min(7,year-int(model_year))
        else:
            i=8
        band=bands[i]
        band[status]+=1
        band["total"]+=1
        if status=="FREE" and r["issues"].strip().casefold()=="no issues":
            band["clear"]+=1
    return bands


@lru_cache(maxsize=4)
def workbook_bands(path,mtime,size,country,year):
    # Cache only the small aggregate; a changed file or a new year gets a fresh calculation.
    from openpyxl import load_workbook
    from imports import rows, sheet_values, val
    book=load_workbook(path,read_only=True,data_only=True,keep_links=False)
    try:
        records=({"status":val(r,"STATUS").upper(),"year":val(r,"Year"),"issues":val(r,"HW issues")}
                 for r in rows(sheet_values(book["main"])) if val(r,"Cntr").upper()==country and val(r,"PC-NAME"))
        return age_table(records,year)
    finally:
        book.close()


def report(db, overrides, saved_workbook=None, year=None):
    year=year or date.today().year
    settings=db.execute("SELECT * FROM local_planning").fetchone()
    price,hires=inputs(overrides.get("unit_cost",Decimal(settings["unit_cents"])/100),
                       overrides.get("extra_employees",settings["extra_employees"]))
    source="Laptop register"
    if saved_workbook and saved_workbook.is_file() and not db.execute("SELECT 1 FROM local_laptop LIMIT 1").fetchone():
        stat=saved_workbook.stat()
        bands=workbook_bands(saved_workbook,stat.st_mtime_ns,stat.st_size,db.country,year)
        source="Saved workbook preview"
    else:
        bands=age_table(db.execute("SELECT status,year,issues FROM local_laptop"),year)
    fresh=sum(r["clear"] for r in bands[:4])
    scenarios=[]
    for age in (5,4):
        replace=sum(r["total"] for r in bands[age+1:8])
        buy=max(0,replace+hires-fresh)
        scenarios.append({"age":age,"replace":replace,"buy":buy,"cost_cents":buy*price})
    return {"year":year,"source":source,"country":db.country,"rows":bands if bands[-1]["total"] else bands[:-1],
            "totals":{k:sum(r[k] for r in bands) for k in (*STATUSES,"total","clear")},
            "fresh":fresh,"scenarios":scenarios,"unit_cents":price,"extra_employees":hires,"revision":settings["revision"]}


