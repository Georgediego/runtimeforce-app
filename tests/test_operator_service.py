import hashlib, sqlite3
from contextlib import contextmanager
from pathlib import Path
import pytest
from app.operator.operator_service import OperatorError, OperatorService

class FakeDB:
    def __init__(self,path):
        self.conn=sqlite3.connect(path)
        self.conn.row_factory=sqlite3.Row
    def get_connection(self): return self.conn
    @contextmanager
    def transaction(self):
        try:
            yield self.conn
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

def test_preview_approve_moves_and_verifies_hashes(tmp_path,monkeypatch):
    home=tmp_path/"home"; folder=home/"Downloads"; folder.mkdir(parents=True)
    monkeypatch.setattr(Path,"home",lambda:home)
    (folder/"invoice.pdf").write_bytes(b"invoice")
    (folder/"photo.png").write_bytes(b"same")
    (folder/"photo-copy.png").write_bytes(b"same")
    service=OperatorService(FakeDB(tmp_path/"db.sqlite"))
    task=service.create_task("u",str(folder))
    assert task["state"]=="awaiting_approval" and len(task["plan"])==3
    assert any(x["category"]=="Duplicates" for x in task["plan"])
    result=service.approve(task["id"],"u",task["plan_hash"])
    assert result["state"]=="completed" and result["result"]["verified"]
    for item in task["plan"]:
        dest=folder/item["destination"]
        assert hashlib.sha256(dest.read_bytes()).hexdigest()==item["sha256"]

def test_rejects_home_and_symlink_paths(tmp_path,monkeypatch):
    home=tmp_path/"home"; folder=home/"Downloads"; folder.mkdir(parents=True)
    link=home/"linked"; link.symlink_to(folder,target_is_directory=True)
    monkeypatch.setattr(Path,"home",lambda:home)
    service=OperatorService(FakeDB(tmp_path/"db.sqlite"))
    with pytest.raises(OperatorError): service.create_task("u",str(home))
    with pytest.raises(OperatorError): service.create_task("u",str(link))

def test_changed_source_and_wrong_plan_are_rejected(tmp_path,monkeypatch):
    home=tmp_path/"home"; folder=home/"Downloads"; folder.mkdir(parents=True)
    monkeypatch.setattr(Path,"home",lambda:home)
    source=folder/"a.txt"; source.write_text("before")
    service=OperatorService(FakeDB(tmp_path/"db.sqlite"))
    task=service.create_task("u",str(folder))
    with pytest.raises(OperatorError): service.approve(task["id"],"u","0"*64)
    source.write_text("after")
    result=service.approve(task["id"],"u",task["plan_hash"])
    assert result["state"]=="failed" and source.read_text()=="after"

def test_interrupted_task_is_not_replayed(tmp_path):
    db=FakeDB(tmp_path/"db.sqlite"); service=OperatorService(db); now=service._now()
    db.get_connection().execute(
      "INSERT INTO operator_tasks VALUES (?,?,?,?,?,?,?,?,?,?)",
      ("task","u","Organize folder",str(tmp_path),"executing","[]","0"*64,None,now,now))
    db.get_connection().commit()
    restarted=OperatorService(db)
    assert restarted.get_task("task","u")["state"]=="needs_attention"
