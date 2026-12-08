"""Local LaptopList HTTP service. IIS may proxy a restricted team workspace."""
import argparse
import getpass
import json
import os
import secrets
import sqlite3
import tempfile
import threading
import time
import webbrowser
import zipfile
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from bi import report as bi_report
from commands import Conflict, PROMPT, ReviewRequired, VerifyAssignment, execute, fields, parse_commands
from exchange import backup, backup_rows, csv_bytes, export_tables, restore, workbook
from imports import apply_plan, plan
from inventory import connect, overview, page
from settings import DATA_DIR
from reconcile import compare

ROOT=Path(__file__).resolve().parent
DEFAULT_DB=DATA_DIR/"laptoplist.sqlite3"
WORKBOOK_PATH_FILE=DEFAULT_DB.with_name("workbook-path.txt")
STATIC={"/":("index.html","text/html"),"/app.js":("app.js","text/javascript"),"/style.css":("style.css","text/css")}
PREVIEWS={}
LOCK=threading.Lock()

def local_workbook(server):
    if getattr(server,"gateway_origin",None):
        return None
    configured=os.environ.get("LAPTOPLIST_WORKBOOK")
    if not configured and WORKBOOK_PATH_FILE.is_file():
        configured=WORKBOOK_PATH_FILE.read_text(encoding="utf-8-sig").strip()
    if configured:
        path=Path(configured).expanduser()
        if path.is_file():
            return path
    return None


def version(db):
    return db.execute("SELECT coalesce(max(id),0) FROM local_command_log WHERE outcome='Applied'").fetchone()[0]


def preview(db,mode,name,raw,scope,complete,actor,can_restore,path):
    if scope!=db.country:
        raise ValueError("Choose a single country.")
    def simulate(db,unused,actor):
        current=version(db)
        if mode=="restore":
            if not can_restore:
                raise PermissionError("Administrator access is required for a restore.")
            payload=backup_rows(raw,db.country)
            result={"counts":{k:len(v) for k,v in payload.items()},"checks":[],"changes":[]}
        elif mode in ("inventory","people","employees"):
            source,cmds,totals,review=plan(db,mode,name,raw,scope,complete)
            counts,checks=apply_plan(db,cmds,source,actor,[],True)
            result={"counts":{**totals,**counts},"checks":checks,"changes":cmds,"review":review}
            payload=(source,cmds)
        else:
            raise ValueError("Unknown import type.")
        return current,result,payload
    current,result,payload=execute(db,[{"type":"import.apply","data":{}}],actor,simulate,preview=True)[0]
    token=secrets.token_urlsafe(24)
    with LOCK:
        for t in list(PREVIEWS):
            if time.monotonic()-PREVIEWS[t][0]>600:
                del PREVIEWS[t]
        if len(PREVIEWS)>=10:
            del PREVIEWS[next(iter(PREVIEWS))]
        PREVIEWS[token]=(time.monotonic(),(path,db.country),actor,current,mode,name,payload)
    return {**result,"token":token}


def apply_preview(db,data,actor,path,admin):
    fields(data,("token","verified"))
    with LOCK:
        item=PREVIEWS.get(data.get("token",""))
    if not item or item[1]!=(path,db.country) or item[2]!=actor or time.monotonic()-item[0]>600:
        raise ValueError("Open a new file preview.")
    stamp,_,_,previous,mode,name,payload=item
    if version(db)!=previous:
        raise Conflict("The workspace changed. Review a new preview.")
    if mode=="restore":
        if not admin:
            raise PermissionError("Administrator access is required for a restore.")
        return restore(db,payload,path,actor)
    source,cmds=payload
    counts,checks=apply_plan(db,cmds,source,actor,data.get("verified",[]),False)
    return {"file":name,"counts":counts,"verified":checks}


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def send(self,data,mime="application/json",status=200,name=""):
        body=json.dumps(data,ensure_ascii=False).encode() if mime=="application/json" else data
        self.send_response(status)
        self.send_header("Content-Type",mime+("; charset=utf-8" if mime.startswith("text/") or mime=="application/json" else ""))
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if name:
            self.send_header("Content-Disposition",f'attachment; filename="{name}"')
        self.end_headers()
        self.wfile.write(body)

    def serve(self,post):
        try:
            server=self.server
            host=self.headers.get("Host","").lower()
            if host not in (f"127.0.0.1:{server.server_port}",f"localhost:{server.server_port}"):
                raise PermissionError("Use the configured LaptopList address.")
            origin=getattr(server,"gateway_origin",None)
            admin=True
            actor=getpass.getuser()
            if origin:
                token=self.headers.get("X-LaptopList-Gateway","").encode()
                actor=self.headers.get("X-LaptopList-Actor","").strip()
                if not secrets.compare_digest(token,server.gateway_key) or not actor:
                    raise PermissionError("Use the LaptopList team site.")
                admin=self.headers.get("X-LaptopList-Admin")=="1"
            else:
                origin=f"http://{host}"
            if post and (self.headers.get("X-LaptopList")!="1" or self.headers.get("Origin",origin)!=origin):
                raise PermissionError("Open LaptopList to submit commands.")
            route=urlsplit(self.path)
            params={k:v[0] for k,v in parse_qs(route.query).items()}
            if not post and route.path in STATIC:
                name,mime=STATIC[route.path]
                return self.send((ROOT/"web"/name).read_bytes(),mime)
            country=params.get("country","")
            if "scope" in params and params["scope"]!=country:
                raise ValueError("Choose a single country.")
            with closing(connect(server.database,country)) as db:
                if not post:
                    return self.read(db,route.path,params,actor,admin)
                size=int(self.headers.get("Content-Length",0))
                limit=128 if params.get("mode")=="restore" else 25
                if route.path=="/api/preview" and params.get("saved")=="1":
                    workbook_path=local_workbook(server)
                    if params.get("mode")!="inventory" or not workbook_path:
                        raise ValueError("Select the inventory workbook from your computer.")
                    return self.send(preview(db,"inventory",workbook_path.name,workbook_path.read_bytes(),country,False,actor,admin,server.database))
                if not 0<size<=limit*1024*1024:
                    raise ValueError(f"Choose a nonempty file under {limit} MB.")
                raw=self.rfile.read(size)
                if route.path=="/api/commands":
                    results=execute(db,parse_commands(raw),actor,lambda db,d,a:apply_preview(db,d,a,server.database,admin))
                    return self.send({"results":results})
                if route.path=="/api/preview":
                    return self.send(preview(db,params.get("mode"),Path(params.get("name","")).name,raw,
                        country,params.get("complete")=="1",actor,admin,server.database))
                if route.path=="/api/compare":
                    db.execute("BEGIN")
                    return self.send(compare(db,params.get("source"),country,params.get("name",""),raw))
                self.send({"error":"Page not found."},status=404)
        except (BrokenPipeError,ConnectionResetError):
            pass
        except (VerifyAssignment,ReviewRequired) as exc:
            self.send({"error":str(exc),"verification":exc.verification},status=409)
        except PermissionError as exc:
            self.send({"error":str(exc)},status=403)
        except Conflict as exc:
            self.send({"error":str(exc)},status=409)
        except (ValueError,TypeError,KeyError,zipfile.BadZipFile,UnicodeError,sqlite3.IntegrityError) as exc:
            self.send({"error":str(exc)},status=400)
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc):
                return self.send({"error":"The workspace is busy. Retry the request."},status=409)
            raise
        except Exception:
            import traceback
            traceback.print_exc()
            self.send({"error":"Operation failed. Check the local server log."},status=500)

    def read(self,db,path,q,actor,admin):
        db.execute("BEGIN")
        if path=="/api/backup":
            with tempfile.TemporaryDirectory() as folder:
                target=Path(folder)/"backup.sqlite3"
                backup(db,target)
                return self.send(target.read_bytes(),"application/octet-stream",name=f"LaptopList-{db.country}.sqlite3")
        if path=="/api/bi":
            return self.send(bi_report(db,q,local_workbook(self.server)))
        if path=="/api/overview":
            return self.send({**overview(db,actor),"can_restore":admin,
                "saved_workbook":local_workbook(self.server) is not None})
        if path=="/api/log":
            return self.send({**page(db,"log",None,q.get("page",1)),"prompt":PROMPT})
        if path=="/api/history":
            return self.send(page(db,q.get("kind"),int(q.get("id","0")),q.get("page",1)))
        if path in ("/api/inventory.csv","/api/people.csv"):
            name="People" if "people" in path else "Inventory"
            return self.send(csv_bytes(*export_tables(db)[name]),"text/csv",name=f"{name}-{db.country}.csv")
        if path=="/api/workbook.xlsx":
            return self.send(workbook(db),"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",name=f"LaptopList-{db.country}.xlsx")
        self.send({"error":"Page not found."},status=404)

    def do_GET(self):
        self.serve(False)

    def do_POST(self):
        self.serve(True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,default=DEFAULT_DB)
    parser.add_argument("--port",type=int,default=18476)
    parser.add_argument("--open",action="store_true")
    parser.add_argument("--initialize-only",action="store_true")
    parser.add_argument("--gateway-origin")
    parser.add_argument("--gateway-key-file",type=Path)
    args=parser.parse_args()
    secret=None
    if args.gateway_origin or args.gateway_key_file:
        if not (args.gateway_origin and args.gateway_origin.startswith("https://") and args.gateway_key_file):
            parser.error("Provide the HTTPS gateway origin and the key file together.")
        secret=args.gateway_key_file.read_bytes().strip()
        if len(secret)<32:
            parser.error("Gateway key must contain at least 32 bytes.")
    args.db.parent.mkdir(parents=True,exist_ok=True)
    with closing(connect(args.db)) as db:
        execute(db,[{"type":"workspace.initialize","data":{}}],"System",bootstrap=True)
    if args.initialize_only:
        return
    url=f"http://127.0.0.1:{args.port}/"
    try:
        server=ThreadingHTTPServer(("127.0.0.1",args.port),Handler)
    except OSError:
        if args.open:
            import urllib.request
            with urllib.request.urlopen(url+"api/overview?country=GR",timeout=3) as reply:
                with closing(connect(args.db)) as db:
                    own_uid=db.execute("SELECT uid FROM workspace").fetchone()[0]
                if json.load(reply).get("workspace_id")==own_uid:
                    webbrowser.open(url)
                    return
        raise
    server.database=args.db
    server.gateway_origin=args.gateway_origin
    server.gateway_key=secret
    if args.open:
        webbrowser.open(url)
    print(f"LaptopList {url} · {args.db}",flush=True)
    with server:
        server.serve_forever()

if __name__=="__main__":
    main()
