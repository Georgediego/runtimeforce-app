"""Safe, reversible Ubuntu-first file organizer for RuntimeForce Operator."""
import hashlib, json, os, uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

class OperatorError(ValueError):
    pass

class OperatorService:
    CATEGORIES = {
        "Documents": {".pdf",".doc",".docx",".odt",".rtf",".txt",".md",".xls",".xlsx",".csv",".ppt",".pptx"},
        "Images": {".png",".jpg",".jpeg",".gif",".webp",".bmp",".svg",".tif",".tiff",".heic"},
        "Audio": {".mp3",".wav",".flac",".aac",".ogg",".m4a"},
        "Video": {".mp4",".mkv",".mov",".avi",".webm",".m4v"},
        "Archives": {".zip",".tar",".gz",".bz2",".xz",".7z",".rar"},
        "Code": {".py",".js",".ts",".html",".css",".json",".yaml",".yml",".toml",".sh",".sql",".go",".rs",".java",".c",".cpp"},
    }
    def __init__(self, db):
        self.db = db
        c = db.get_connection()
        c.executescript("""
        CREATE TABLE IF NOT EXISTS operator_tasks (
          id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT NOT NULL,
          root_path TEXT NOT NULL, state TEXT NOT NULL, plan_json TEXT NOT NULL,
          plan_hash TEXT NOT NULL, result_json TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_operator_tasks_user ON operator_tasks(user_id, created_at DESC);
        CREATE TABLE IF NOT EXISTS operator_task_steps (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES operator_tasks(id) ON DELETE CASCADE,
          sequence INTEGER NOT NULL, source_path TEXT NOT NULL, destination_path TEXT NOT NULL,
          content_hash TEXT NOT NULL, state TEXT NOT NULL, result_json TEXT,
          UNIQUE(task_id, sequence)
        );
        """)
        c.commit()
        self.recover_interrupted_tasks()

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _hash(path):
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def _root(raw):
        if not raw or not str(raw).strip():
            raise OperatorError("Select a folder.")
        p = Path(raw).expanduser()
        if not p.is_absolute() or ".." in p.parts:
            raise OperatorError("Use an absolute folder path without parent traversal.")
        current = Path(p.anchor)
        for part in p.parts[1:]:
            current /= part
            if current.is_symlink():
                raise OperatorError("Symbolic-link paths are not allowed.")
        if not p.is_dir():
            raise OperatorError("Selected folder does not exist.")
        root, home = p.resolve(strict=True), Path.home().resolve(strict=True)
        if root == home or home not in root.parents:
            raise OperatorError("Select a folder inside your home directory, not the home directory itself.")
        return root

    def _plan(self, root):
        organized = root / "Organized"
        if organized.is_symlink():
            raise OperatorError("Organized/ cannot be a symbolic link.")
        files = [p for p in sorted(root.iterdir(), key=lambda x: x.name.casefold())
                 if not p.name.startswith(".") and p.name != "Organized" and p.is_file() and not p.is_symlink()]
        if len(files) > 5000:
            raise OperatorError("Maximum 5000 direct-child files per task.")
        groups, hashes = defaultdict(list), {}
        for p in files:
            digest = self._hash(p)
            hashes[p] = digest
            groups[digest].append(p)
        used, plan = set(), []
        for p in files:
            duplicate = len(groups[hashes[p]]) > 1 and p != groups[hashes[p]][0]
            category = "Duplicates" if duplicate else next(
                (k for k,v in self.CATEGORIES.items() if p.suffix.lower() in v), "Other")
            dest = Path("Organized") / category / p.name
            n = 1
            while str(dest).casefold() in used or (root / dest).exists():
                n += 1
                dest = Path("Organized") / category / f"{p.stem} ({n}){p.suffix}"
            used.add(str(dest).casefold())
            plan.append({"source":p.name,"destination":str(dest),"sha256":hashes[p],
                         "size":p.stat().st_size,"category":category,
                         "reason":"Exact duplicate by SHA-256" if duplicate else f"File type: {category}"})
        return plan

    def create_task(self, user, folder):
        root = self._root(folder)
        plan = self._plan(root)
        if not plan:
            raise OperatorError("No eligible direct-child files found.")
        task_id, now = str(uuid.uuid4()), self._now()
        raw = json.dumps(plan, ensure_ascii=False, separators=(",",":"))
        digest = hashlib.sha256(raw.encode()).hexdigest()
        c = self.db.get_connection()
        with self.db.transaction():
            c.execute("INSERT INTO operator_tasks VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (task_id,user,"Organize folder",str(root),"awaiting_approval",raw,digest,None,now,now))
            for i,item in enumerate(plan,1):
                c.execute("INSERT INTO operator_task_steps VALUES (?,?,?,?,?,?,?,?)",
                          (str(uuid.uuid4()),task_id,i,item["source"],item["destination"],item["sha256"],"pending",None))
        return self.get_task(task_id,user)

    def list_tasks(self,user):
        rows = self.db.get_connection().execute(
            "SELECT id,title,state,created_at,updated_at,result_json FROM operator_tasks WHERE user_id=? ORDER BY created_at DESC LIMIT 50",(user,)).fetchall()
        out=[]
        for row in rows:
            d=dict(row); d["result"]=json.loads(d.pop("result_json") or "null"); out.append(d)
        return out

    def get_task(self,task_id,user):
        c=self.db.get_connection()
        row=c.execute("SELECT * FROM operator_tasks WHERE id=? AND user_id=?",(task_id,user)).fetchone()
        if not row: raise OperatorError("Operator task not found.")
        d=dict(row); d["plan"]=json.loads(d.pop("plan_json")); d["result"]=json.loads(d.pop("result_json") or "null")
        steps=c.execute("SELECT sequence,source_path,destination_path,state,result_json FROM operator_task_steps WHERE task_id=? ORDER BY sequence",(task_id,)).fetchall()
        d["steps"]=[]
        for step in steps:
            item=dict(step); item["result"]=json.loads(item.pop("result_json") or "null"); d["steps"].append(item)
        return d

    def approve(self,task_id,user,plan_hash):
        task=self.get_task(task_id,user)
        if task["state"]!="awaiting_approval": raise OperatorError("Task is not awaiting approval.")
        if plan_hash != task["plan_hash"]: raise OperatorError("Plan changed. Create and review a new preview.")
        root=self._root(task["root_path"]); c=self.db.get_connection()
        with self.db.transaction():
            claimed=c.execute("UPDATE operator_tasks SET state='executing',updated_at=? WHERE id=? AND user_id=? AND state='awaiting_approval' AND plan_hash=?",
                              (self._now(),task_id,user,plan_hash))
            if claimed.rowcount != 1: raise OperatorError("Task was already approved, cancelled, or changed.")
        moved,errors=[],[]
        for i,item in enumerate(task["plan"],1):
            src,dst=root/item["source"],root/item["destination"]
            try:
                parent=root/"Organized"/item["category"]
                resolved=dst.resolve(strict=False)
                if src.parent!=root or root not in resolved.parents or resolved.parent!=parent.resolve(strict=False):
                    raise OperatorError("Planned path escaped the selected folder.")
                if (root/"Organized").is_symlink() or parent.is_symlink() or src.is_symlink() or not src.is_file():
                    raise OperatorError("Source or destination is no longer a safe regular path.")
                if self._hash(src)!=item["sha256"]: raise OperatorError("Source changed after preview.")
                if dst.exists() or dst.is_symlink(): raise OperatorError("Destination exists; refusing to overwrite.")
                parent.mkdir(parents=True,exist_ok=True)
                os.replace(src,dst)
                if not dst.is_file() or self._hash(dst)!=item["sha256"]: raise OperatorError("Post-move hash verification failed.")
                result={"success":True,"verified":True,"sha256":item["sha256"]}
                moved.append({"source":item["source"],"destination":item["destination"]})
                state="completed"
            except Exception as exc:
                result={"success":False,"verified":False,"error":str(exc)[:300]}
                errors.append({"source":item["source"],"error":str(exc)[:300]})
                state="failed"
            with self.db.transaction():
                c.execute("UPDATE operator_task_steps SET state=?,result_json=? WHERE task_id=? AND sequence=?",
                          (state,json.dumps(result,ensure_ascii=False),task_id,i))
                c.execute("UPDATE operator_tasks SET updated_at=? WHERE id=?",(self._now(),task_id))
        final="completed" if not errors else ("partially_completed" if moved else "failed")
        report={"completed":len(moved),"failed":len(errors),"moved":moved,"errors":errors,
                "verified":len(moved)==len(task["plan"]),
                "note":"Files were moved, not deleted. Review Organized/ to reverse a move manually."}
        with self.db.transaction():
            c.execute("UPDATE operator_tasks SET state=?,result_json=?,updated_at=? WHERE id=?",
                      (final,json.dumps(report,ensure_ascii=False),self._now(),task_id))
        return self.get_task(task_id,user)

    def cancel(self,task_id,user):
        c=self.db.get_connection()
        with self.db.transaction():
            cur=c.execute("UPDATE operator_tasks SET state='cancelled',updated_at=? WHERE id=? AND user_id=? AND state='awaiting_approval'",
                          (self._now(),task_id,user))
            if cur.rowcount!=1: raise OperatorError("Only a preview awaiting approval can be cancelled.")
        return self.get_task(task_id,user)

    def recover_interrupted_tasks(self):
        c=self.db.get_connection()
        with self.db.transaction():
            cur=c.execute("UPDATE operator_tasks SET state='needs_attention',updated_at=? WHERE state='executing'",(self._now(),))
        return cur.rowcount
