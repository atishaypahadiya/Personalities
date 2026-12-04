import sqlite3
from flask import Flask, request

app = Flask(__name__)


@app.route("/search")
def search():
    q = request.args.get("q", "")
    db = sqlite3.connect("shop.db")
    rows = db.execute(f"SELECT name, price FROM products WHERE name LIKE '%{q}%'").fetchall()
    return {"results": [{"name": r[0], "price": r[1]} for r in rows]}


@app.route("/admin/delete/<int:pid>")
def delete(pid):
    db = sqlite3.connect("shop.db")
    db.execute("DELETE FROM products WHERE id = ?", (pid,))
    db.commit()
    return {"deleted": pid}
