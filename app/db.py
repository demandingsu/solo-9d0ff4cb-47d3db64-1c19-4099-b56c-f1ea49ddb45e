"""SQLite 连接、建表与仓储函数。

数据库文件路径由环境变量 ``DB_PATH`` 指定，默认放在项目根的 ``data/`` 下；
Docker Compose 中挂载到 ``/data/board_depth.db`` 以持久化。
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from flask import g

from . import engine

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = os.environ.get("DB_PATH", str(PROJECT_ROOT / "data" / "board_depth.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS board (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT    NOT NULL DEFAULT '未命名展板',
    width_mm      REAL    NOT NULL,
    height_mm     REAL    NOT NULL,
    thickness_mm   REAL    NOT NULL,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at    TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS strip (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    board_id   INTEGER NOT NULL REFERENCES board(id) ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    face       TEXT    NOT NULL CHECK (face IN ('front','back')),
    label      TEXT    NOT NULL DEFAULT '',
    created_at TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (board_id, seq)
);

CREATE TABLE IF NOT EXISTS hole (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    strip_id          INTEGER NOT NULL REFERENCES strip(id) ON DELETE CASCADE,
    board_id          INTEGER NOT NULL REFERENCES board(id) ON DELETE CASCADE,
    seq               INTEGER NOT NULL,
    x_mm              REAL    NOT NULL,
    y_mm              REAL    NOT NULL,
    diameter_mm       REAL    NOT NULL,
    actual_depth_mm   REAL,
    actual_updated_at TEXT,
    created_at        TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (strip_id, seq)
);

-- 实钻深度回填流水（只增不改，便于追溯“只能加深”）
CREATE TABLE IF NOT EXISTS depth_audit (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    hole_id        INTEGER NOT NULL REFERENCES hole(id) ON DELETE CASCADE,
    depth_mm       REAL    NOT NULL,
    old_depth_mm   REAL,
    note           TEXT    NOT NULL DEFAULT '',
    created_at     TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 方案版本快照：每次生成 / 实测后重排都新增一版；旧 active 置为 retired
CREATE TABLE IF NOT EXISTS plan (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    board_id          INTEGER NOT NULL REFERENCES board(id) ON DELETE CASCADE,
    version           INTEGER NOT NULL,
    status            TEXT    NOT NULL CHECK (status IN ('active','retired','infeasible')),
    source            TEXT    NOT NULL DEFAULT 'generate',
    message           TEXT    NOT NULL DEFAULT '',
    combos_json       TEXT    NOT NULL DEFAULT '[]',
    choice_json       TEXT    NOT NULL DEFAULT '{}',
    report_json       TEXT,
    diagnostics_json  TEXT    NOT NULL DEFAULT '[]',
    meta_json         TEXT    NOT NULL DEFAULT '{}',
    min_residual_mm   REAL,
    retired_reason    TEXT    NOT NULL DEFAULT '',
    created_at        TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (board_id, version)
);

CREATE INDEX IF NOT EXISTS idx_strip_board ON strip(board_id);
CREATE INDEX IF NOT EXISTS idx_hole_board ON hole(board_id);
CREATE INDEX IF NOT EXISTS idx_hole_strip ON hole(strip_id);
CREATE INDEX IF NOT EXISTS idx_plan_board ON plan(board_id, version);
CREATE INDEX IF NOT EXISTS idx_audit_hole ON depth_audit(hole_id);
"""


# ---------------------------------------------------------------------------
# 连接管理
# ---------------------------------------------------------------------------
def connect(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_db(db_path: str | None = None) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect()
    return g.db


def close_db(_exc: BaseException | None = None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


# ---------------------------------------------------------------------------
# 序列化
# ---------------------------------------------------------------------------
def _parse_json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def parse_plan(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row["id"],
        "board_id": row["board_id"],
        "version": row["version"],
        "status": row["status"],
        "source": row["source"],
        "message": row["message"],
        "combos": _parse_json(row["combos_json"], []),
        "choice": _parse_json(row["choice_json"], {}),
        "report": _parse_json(row["report_json"], None),
        "diagnostics": _parse_json(row["diagnostics_json"], []),
        "meta": _parse_json(row["meta_json"], {}),
        "min_residual_mm": row["min_residual_mm"],
        "retired_reason": row["retired_reason"],
        "created_at": row["created_at"],
    }


def plan_summary(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": plan["id"],
        "version": plan["version"],
        "status": plan["status"],
        "source": plan["source"],
        "message": plan["message"],
        "min_residual_mm": plan["min_residual_mm"],
        "retired_reason": plan["retired_reason"],
        "created_at": plan["created_at"],
        "total_assignments": plan.get("meta", {}).get("total_assignments"),
    }


def load_board(conn: sqlite3.Connection, board_id: int) -> dict[str, Any] | None:
    brow = conn.execute("SELECT * FROM board WHERE id = ?", (board_id,)).fetchone()
    if brow is None:
        return None
    board = {
        "id": brow["id"],
        "name": brow["name"],
        "width_mm": brow["width_mm"],
        "height_mm": brow["height_mm"],
        "thickness_mm": brow["thickness_mm"],
        "created_at": brow["created_at"],
        "updated_at": brow["updated_at"],
        "strips": [],
    }
    srows = conn.execute(
        "SELECT * FROM strip WHERE board_id = ? ORDER BY seq ASC, id ASC", (board_id,)
    ).fetchall()
    for srow in srows:
        strip = {
            "id": srow["id"],
            "seq": srow["seq"],
            "face": srow["face"],
            "label": srow["label"],
            "created_at": srow["created_at"],
            "holes": [],
        }
        hrows = conn.execute(
            "SELECT * FROM hole WHERE strip_id = ? ORDER BY seq ASC, id ASC",
            (srow["id"],),
        ).fetchall()
        for hrow in hrows:
            strip["holes"].append({
                "id": hrow["id"],
                "seq": hrow["seq"],
                "x_mm": hrow["x_mm"],
                "y_mm": hrow["y_mm"],
                "diameter_mm": hrow["diameter_mm"],
                "actual_depth_mm": hrow["actual_depth_mm"],
                "actual_updated_at": hrow["actual_updated_at"],
            })
        board["strips"].append(strip)
    return board


def list_boards(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT b.*,
               (SELECT COUNT(*) FROM strip s WHERE s.board_id = b.id) AS strip_count,
               (SELECT COUNT(*) FROM hole h WHERE h.board_id = b.id) AS hole_count,
               (SELECT p.status FROM plan p WHERE p.board_id = b.id
                  ORDER BY version DESC, id DESC LIMIT 1) AS latest_plan_status,
               (SELECT p.min_residual_mm FROM plan p WHERE p.board_id = b.id
                  ORDER BY version DESC, id DESC LIMIT 1) AS latest_min_residual
        FROM board b
        ORDER BY b.id DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def board_detail(conn: sqlite3.Connection, board_id: int) -> dict[str, Any] | None:
    board = load_board(conn, board_id)
    if board is None:
        return None
    plan_rows = conn.execute(
        "SELECT * FROM plan WHERE board_id = ? ORDER BY version DESC, id DESC",
        (board_id,),
    ).fetchall()
    plans = [parse_plan(r) for r in plan_rows]
    board["plans"] = [plan_summary(p) for p in plans]
    board["plan"] = plans[0] if plans else None
    audits = conn.execute(
        """
        SELECT a.*, h.seq AS hole_seq, h.strip_id, s.label AS strip_label, s.face
        FROM depth_audit a
        JOIN hole h ON h.id = a.hole_id
        JOIN strip s ON s.id = h.strip_id
        WHERE h.board_id = ?
        ORDER BY a.id DESC
        LIMIT 200
        """,
        (board_id,),
    ).fetchall()
    board["depth_audits"] = [dict(r) for r in audits]
    return board


# ---------------------------------------------------------------------------
# 写操作
# ---------------------------------------------------------------------------
def create_board(conn: sqlite3.Connection, data: dict[str, Any]) -> int:
    cur = conn.execute(
        "INSERT INTO board (name, width_mm, height_mm, thickness_mm) VALUES (?, ?, ?, ?)",
        (
            str(data.get("name") or "未命名展板"),
            float(data["width_mm"]),
            float(data["height_mm"]),
            float(data["thickness_mm"]),
        ),
    )
    board_id = int(cur.lastrowid)
    for si, strip in enumerate(data.get("strips", []), start=1):
        label = str(strip.get("label") or f"挂条{si}")
        scur = conn.execute(
            "INSERT INTO strip (board_id, seq, face, label) VALUES (?, ?, ?, ?)",
            (board_id, si, strip["face"], label),
        )
        strip_id = int(scur.lastrowid)
        for hi, hole in enumerate(strip["holes"], start=1):
            conn.execute(
                """
                INSERT INTO hole (strip_id, board_id, seq, x_mm, y_mm, diameter_mm)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    strip_id, board_id, hi,
                    float(hole["x_mm"]), float(hole["y_mm"]), float(hole["diameter_mm"]),
                ),
            )
    conn.commit()
    return board_id


def add_strip(conn: sqlite3.Connection, board_id: int, strip: dict[str, Any]) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM strip WHERE board_id = ?",
        (board_id,),
    ).fetchone()
    seq = int(row["next_seq"])
    label = str(strip.get("label") or f"挂条{seq}")
    cur = conn.execute(
        "INSERT INTO strip (board_id, seq, face, label) VALUES (?, ?, ?, ?)",
        (board_id, seq, strip["face"], label),
    )
    strip_id = int(cur.lastrowid)
    for hi, hole in enumerate(strip["holes"], start=1):
        conn.execute(
            """
            INSERT INTO hole (strip_id, board_id, seq, x_mm, y_mm, diameter_mm)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (strip_id, board_id, hi,
             float(hole["x_mm"]), float(hole["y_mm"]), float(hole["diameter_mm"])),
        )
    conn.commit()
    return strip_id


def delete_strip(conn: sqlite3.Connection, strip_id: int) -> int | None:
    row = conn.execute("SELECT board_id FROM strip WHERE id = ?", (strip_id,)).fetchone()
    if row is None:
        return None
    conn.execute("DELETE FROM strip WHERE id = ?", (strip_id,))
    conn.commit()
    return int(row["board_id"])


def delete_board(conn: sqlite3.Connection, board_id: int) -> bool:
    cur = conn.execute("DELETE FROM board WHERE id = ?", (board_id,))
    conn.commit()
    return cur.rowcount > 0


def update_board_dims(conn: sqlite3.Connection, board_id: int, data: dict[str, Any]) -> None:
    conn.execute(
        """
        UPDATE board SET name = COALESCE(?, name),
                          width_mm = COALESCE(?, width_mm),
                          height_mm = COALESCE(?, height_mm),
                          thickness_mm = COALESCE(?, thickness_mm),
                          updated_at = datetime('now','localtime')
        WHERE id = ?
        """,
        (
            data.get("name"),
            data.get("width_mm"), data.get("height_mm"), data.get("thickness_mm"),
            board_id,
        ),
    )
    conn.commit()


def get_hole(conn: sqlite3.Connection, hole_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM hole WHERE id = ?", (hole_id,)).fetchone()


def record_actual_depth(conn: sqlite3.Connection, hole_id: int,
                        depth: float, note: str = "") -> tuple[str, float | None]:
    """回填实钻深度。返回 (状态, 旧值)；状态为 ok / not_found / not_deeper。"""
    row = get_hole(conn, hole_id)
    if row is None:
        return "not_found", None
    old = row["actual_depth_mm"]
    if old is not None and depth + engine.EPS < float(old):
        return "not_deeper", float(old)
    conn.execute(
        "UPDATE hole SET actual_depth_mm = ?, "
        "actual_updated_at = datetime('now','localtime') WHERE id = ?",
        (depth, hole_id),
    )
    conn.execute(
        "INSERT INTO depth_audit (hole_id, depth_mm, old_depth_mm, note) VALUES (?, ?, ?, ?)",
        (hole_id, depth, old, note),
    )
    conn.commit()
    return "ok", (float(old) if old is not None else None)


def retire_active_plans(conn: sqlite3.Connection, board_id: int, reason: str) -> int:
    cur = conn.execute(
        "UPDATE plan SET status = 'retired', retired_reason = ? "
        "WHERE board_id = ? AND status = 'active'",
        (reason, board_id),
    )
    conn.commit()
    return cur.rowcount


def get_plan(conn: sqlite3.Connection, plan_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM plan WHERE id = ?", (plan_id,)).fetchone()
    return parse_plan(row)


def record_plan_rule_violations(conn: sqlite3.Connection, plan_id: int,
                                violations: list[str]) -> None:
    """把旧表违规明细写入该方案快照的 meta，便于反复打开时仍能看到原因。"""
    row = conn.execute("SELECT meta_json FROM plan WHERE id = ?", (plan_id,)).fetchone()
    if row is None:
        return
    meta = _parse_json(row["meta_json"], {})
    meta["rule_violations"] = [str(v) for v in violations]
    meta["rule_check"] = "violation"
    conn.execute("UPDATE plan SET meta_json = ? WHERE id = ?",
                 (json.dumps(meta, ensure_ascii=False), plan_id))
    conn.commit()


def insert_plan(conn: sqlite3.Connection, board_id: int, result: dict[str, Any],
                source: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS v FROM plan WHERE board_id = ?",
        (board_id,),
    ).fetchone()
    version = int(row["v"])
    status = "active" if result["feasible"] else "infeasible"
    report = result.get("report")
    cur = conn.execute(
        """
        INSERT INTO plan (board_id, version, status, source, message, combos_json,
                          choice_json, report_json, diagnostics_json, meta_json,
                          min_residual_mm)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            board_id, version, status, source, result.get("message", ""),
            json.dumps(result.get("combos", []), ensure_ascii=False),
            json.dumps(result.get("choice", {}), ensure_ascii=False),
            json.dumps(report, ensure_ascii=False) if report is not None else None,
            json.dumps(result.get("diagnostics", []), ensure_ascii=False),
            json.dumps({
                "total_assignments": result.get("total_assignments"),
                "unavailable_b_strips": result.get("unavailable_b_strips", []),
                "rule_version": engine.PLAN_RULE_VERSION,
            }, ensure_ascii=False),
            report.get("min_residual_mm") if report else None,
        ),
    )
    plan_id = int(cur.lastrowid)
    conn.commit()
    return parse_plan(conn.execute("SELECT * FROM plan WHERE id = ?", (plan_id,)).fetchone())  # type: ignore[return-value]
